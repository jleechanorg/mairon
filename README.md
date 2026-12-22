# Mairon

Mairon brings chats, tracked work, and review decisions into one workspace. This repository contains the iOS and macOS app, the desktop web UI and local proxy, the Rust runtime, and Python integration tools.

See [Mairon's guide](mairon/README.md) for setup and the [desktop guide](mairon/desktop/README.md) for the web UI. The original directory layout keeps shared fixtures, scripts, and the application project relative to each other. Dot remains an optional external integration. No environment or account credentials are included; follow the setup docs to configure your own.

## System architecture (evolving)

Today, Mairon coordinates parallel AI coding agents inside **macOS `cmux`** around a ranked priority file (`mairon/priorities.json`). Work is split into three focused roles plus a lightweight deterministic watchdog:

- **Release & P0 coordinator** — tracks release gates, high-priority fixes, and human approvals.
- **P1 coordinator** — delegates lower-priority roadmap work to cloud agents first.
- **Cloud health & saturation coordinator** — monitors remote agent availability, heartbeats, and network reachability.
- **Deterministic watchdog** ([`scripts/mairon_watchdog.py`](scripts/mairon_watchdog.py)) — a zero-LLM script that runs every 10 minutes to check freshness and health and writes a small JSON status snapshot.

Local agents run on macOS (`cmux` CLI) or Linux (terminal agents). Cloud agents are organized into high-capacity seats (used first) and scarce seats (used selectively). The **Mairon iOS and macOS app** is a work in progress designed to standardize this workflow, and the architecture keeps evolving as we learn from daily use.

```mermaid
flowchart LR
    P["Priority Config"] --> Hub["Orchestrators (P0, P1, Cloud Health)"]
    Hub --> State["Small JSON Status Snapshots"]
    State --> WD["Deterministic Watchdog (0 LLM, every 10m)"]
    WD --> Health["Health Snapshot (under 1 KB)"]
    Hub --> Local["Local Agents (macOS / Linux)"]
    Hub --> Cloud["Cloud Agents (High-capacity first, scarce selectively)"]
    App["Mairon iOS / macOS App (WIP)"] -.->|standardizes| Hub
```

See [Mairon system architecture](docs/architecture/cmux-mairon-system.md) (and the interactive [color-coded HTML diagram](docs/architecture/cmux-mairon-system.html)) for the full diagrams and how the setup evolved after DevFest LA (Dec 2026).

## Muse

Muse pauses on approval cards, so unattended or scheduled Muse tasks can stall waiting for a manual click. To reduce those manual approval prompts, use the [Auto Approve for Muse](https://chromewebstore.google.com/detail/muse-auto-approve/hbcimibdadjhancbpjibbhnhlcflmoii) browser extension (`muse-auto-approve`, [source](https://github.com/homieyangg/muse-auto-approve)), which clicks Allow on muse.ai approval cards.

Run it in **"Only what I trust"** mode, where new sites, actions, and chats still pause for you to approve. Avoid **"Allow everything"** combined with **"Include actions"**: in that combination, a checkout prompt phrased like a site-access request can be approved when the page's bridge data is missing, and an unmarked Allow/Deny dialog that names a domain can be auto-clicked.

## Auto-approver Chrome extensions

All auto-approver browser extensions live under [`extensions/`](extensions/); see [`extensions/README.md`](extensions/README.md) for the canonical index (versions, match patterns, settings, install, packaging and per-extension tests). Four unpacked Manifest V3 extensions: `dot-auto-approve` 1.1.0 (ChatGPT: `chatgpt.com`, `chat.openai.com`), `duet-auto-approve` 1.1.0 (Claude: `claude.ai`), `gemini-agent-auto-approve` 1.5.0 (`gemini.google.com`) and `muse-auto-approve` 2.1.0 (`muse.ai/*`). None is published to the Chrome Web Store.

### Payment hold

All four extensions hold only payment/billing cards: cards whose text or button labels mention a purchase, payment, billing, subscribe, stripe/paypal, invoice, credit card/debit card, pay now, place an order, wallet, top-up, add credits, upgrade to plus/pro/team/business, or the matching CJK/Japanese terms. The rule lives in the shared [`extensions/shared/payment-hold.js`](extensions/shared/payment-hold.js), generated into each extension as `payment-hold.js`. "checkout" is never matched, so a git "clean checkout of main" snippet (or "proceed to checkout") is not treated as a purchase. There is no command denylist: delete/reset, sign out, revoke, external send, API keys/passwords and destructive shell/git commands are auto-approved. Dot and Duet use a configurable cooldown (default 1500 ms) with per-card dedup; Muse relies on a settle window and dedup; Gemini has a retry cap only, with no global cooldown. Held-card markers are documented in [`extensions/README.md`](extensions/README.md).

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
