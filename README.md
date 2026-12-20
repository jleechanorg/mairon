# Mairon

Mairon brings chats, tracked work, and review decisions into one workspace. This repository contains the iOS and macOS app, the desktop web UI and local proxy, the Rust runtime, and Python integration tools.

See [Mairon's guide](mairon/README.md) for setup and the [desktop guide](mairon/desktop/README.md) for the web UI. The original directory layout keeps shared fixtures, scripts, and the application project relative to each other. Dot remains an optional external integration. No environment or account credentials are included; follow the setup docs to configure your own.

## Muse

Muse pauses on approval cards, so unattended or scheduled Muse tasks can stall waiting for a manual click. To reduce those manual approval prompts, use the [Auto Approve for Muse](https://chromewebstore.google.com/detail/muse-auto-approve/hbcimibdadjhancbpjibbhnhlcflmoii) browser extension (`muse-auto-approve`, [source](https://github.com/homieyangg/muse-auto-approve)), which clicks Allow on muse.ai approval cards.

Run it in **"Only what I trust"** mode, where new sites, actions, and chats still pause for you to approve. Avoid **"Allow everything"** combined with **"Include actions"**: in that combination, a checkout prompt phrased like a site-access request can be approved when the page's bridge data is missing, and an unmarked Allow/Deny dialog that names a domain can be auto-clicked.

## Auto-approver Chrome extensions

All auto-approver browser extensions live under [`extensions/`](extensions/); see [`extensions/README.md`](extensions/README.md) for the canonical index (versions, match patterns, settings, install, packaging and per-extension tests). Four unpacked Manifest V3 extensions: `dot-auto-approve` 1.1.0 (ChatGPT: `chatgpt.com`, `chat.openai.com`), `duet-auto-approve` 1.1.0 (Claude: `claude.ai`), `gemini-agent-auto-approve` 1.5.0 (`gemini.google.com`) and `muse-auto-approve` 2.1.0 (`muse.ai/*`). None is published to the Chrome Web Store.

### Safety guardrails

Each extension keeps a denylist it never auto-approves: purchases, billing, delete/reset, sign-out, revoke/disconnect, external sends, credentials and destructive commands are held for a person. Dot and Duet use a configurable cooldown (default 1500 ms) with per-card dedup; Muse relies on a settle window and dedup; Gemini has a retry cap only, with no global cooldown. Per-extension denylists and held-card markers are documented in [`extensions/README.md`](extensions/README.md).

### Tests

```sh
(cd extensions/muse-auto-approve && node --test test/*.test.js)
(cd extensions/gemini-agent-auto-approve && node --test)
(cd extensions/dot-auto-approve && node --test test/*.test.mjs)
(cd extensions/duet-auto-approve && node --test test/*.test.mjs)
```

### Updating

Pull the latest `main`, copy the updated extension folder over any copied folder such as `~/extensions/<name>`, click **Reload** on `chrome://extensions`, then refresh the target site's tabs. Unpacked install steps are in [`extensions/README.md`](extensions/README.md).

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
