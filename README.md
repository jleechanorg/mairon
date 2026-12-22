# Mairon

Mairon brings agent chats, tracked work, and review decisions into one workspace. This repository contains the iOS and macOS app, a desktop web UI with a local proxy, a Rust runtime, Python integration tools, and optional browser auto-approver extensions.

No account credentials or environment files are included in this repo; follow the setup guides to configure your own.

## Getting started

- **App & core:** See [Mairon's guide](mairon/README.md) for local setup.
- **Desktop web UI:** See the [desktop guide](mairon/desktop/README.md) for running the web interface and local proxy.
- **Optional external integrations:** Mairon can connect to external chat-based assistants (such as ChatGPT-driven "Dot" workflows) when configured locally.

## System architecture (evolving)

Today, Mairon coordinates parallel AI coding agents inside **macOS `cmux`** (a macOS terminal multiplexer for managing multiple agent terminals) around a single ranked priority config ([`mairon/priorities.json`](mairon/priorities.json)). Work is split into three focused roles plus a lightweight deterministic watchdog:

- **Release & Priority 0 coordinator** — tracks release gates, high-priority fixes, and human approvals.
- **Priority 1 coordinator** — delegates secondary roadmap work to cloud agents first.
- **Cloud health & saturation coordinator** — monitors remote agent availability, heartbeats, and network reachability.
- **Deterministic watchdog** ([`scripts/mairon_watchdog.py`](scripts/mairon_watchdog.py)) — a zero-LLM script that runs every 10 minutes to check freshness and health and writes a compact JSON status snapshot.

Local agents run on macOS (`cmux` CLI) or Linux (standard terminal agents). Cloud agents are grouped into high-capacity seats (used first) and scarce seats (used selectively). The **Mairon iOS and macOS app** is a work in progress designed to standardize this workflow, and the architecture keeps evolving as we learn from daily use.

```mermaid
flowchart LR
    P["Priority Config"] --> Hub["Orchestrators (Priority 0, Priority 1, Cloud Health)"]
    Hub --> State["Small JSON Status Snapshots"]
    State --> WD["Deterministic Watchdog (0 LLM, every 10m)"]
    WD --> Health["Health Snapshot (under 1 KB)"]
    Hub --> Local["Local Agents (macOS / Linux)"]
    Hub --> Cloud["Cloud Agents (High-capacity first, scarce selectively)"]
    App["Mairon iOS / macOS App (WIP)"] -.->|standardizes| Hub
```

See the interactive **[color-coded system diagram](docs/architecture/cmux-mairon-system.html)** (open locally in a browser) and [Mairon system architecture](docs/architecture/cmux-mairon-system.md) for the full diagrams and how the setup evolved after a Dec 2026 DevFest LA talk on AI-assisted development.

## Browser auto-approver extensions

Unpacked browser extensions for reducing manual confirmation clicks on supported AI web apps live under [`extensions/`](extensions/). See [`extensions/README.md`](extensions/README.md) for the full index (versions, site patterns, settings, install steps, and tests).

Included unpacked Manifest V3 extensions (not published to the Chrome Web Store):
- `dot-auto-approve` 1.1.0 — ChatGPT (`chatgpt.com`, `chat.openai.com`)
- `duet-auto-approve` 1.1.0 — Claude (`claude.ai`)
- `gemini-agent-auto-approve` 1.5.0 — Gemini (`gemini.google.com`)
- `muse-auto-approve` 2.1.0 — Muse (`muse.ai/*`, a browser-based AI agent)

> [!WARNING]
> These unpacked extensions have **no command denylist**. Destructive shell/git commands, sign-outs, external sends, and credential-related prompts can be auto-approved. The shared rule in [`extensions/shared/payment-hold.js`](extensions/shared/payment-hold.js) pauses only on payment/billing keywords (purchase, subscribe, stripe/paypal, invoice, card, pay now, add credits, plan upgrades, and matching CJK terms). The word `"checkout"` is intentionally **not** matched so git commands like `clean checkout of main` are not blocked.

Note on Muse: a separate *third-party* extension, [Auto Approve for Muse](https://chromewebstore.google.com/detail/muse-auto-approve/hbcimibdadjhancbpjibbhnhlcflmoii) ([source](https://github.com/homieyangg/muse-auto-approve)), is published on the Chrome Web Store. It is distinct from the unpacked `extensions/muse-auto-approve` in this repo. If you use that third-party extension, run it in **"Only what I trust"** mode rather than **"Allow everything"** + **"Include actions"**, because missing bridge data can cause billing-style prompts to be treated as site-access requests.

### Extension tests

```sh
(cd extensions/muse-auto-approve && node --test test/*.test.js)
(cd extensions/gemini-agent-auto-approve && node --test)
(cd extensions/dot-auto-approve && node --test test/*.test.mjs)
(cd extensions/duet-auto-approve && node --test test/*.test.mjs)
```

### Updating unpacked extensions

Pull the latest `main`, copy the updated extension folder over your local copy (for example `~/extensions/<name>`), click **Reload** on `chrome://extensions`, and refresh the target site's tabs. See [`extensions/README.md`](extensions/README.md) for full install steps.

## Checks

From the repo root, with Python 3.12, Node 22, and Rust 1.89 or later:

```sh
(cd mairon/desktop && npm ci && npm test && npm run build)
python -m unittest discover -s tests -p 'test_mairon_*.py'
python -m unittest mairon.desktop.test_server
cargo test --locked --manifest-path mairon/runtime/Cargo.toml
```

If you use an optional local script bridge for ChatGPT-based assistant testing, set `MAIRON_TEST_DOT_SCRIPT` to its path. On macOS with Xcode, `swift test --package-path mairon` runs the Swift core tests. The GitHub Actions build checks run against an iPhone simulator and do not sign or publish an app.

This repository is a standalone extraction of Mairon; its build workflow does not authorize or perform merges or deployments.
