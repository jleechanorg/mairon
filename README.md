# Mairon

Mairon brings chats, tracked work, and review decisions into one workspace. This repository contains the iOS and macOS app, the desktop web UI and local proxy, the Rust runtime, and Python integration tools.

See [Mairon's guide](mairon/README.md) for setup and the [desktop guide](mairon/desktop/README.md) for the web UI. The original directory layout keeps shared fixtures, scripts, and the application project relative to each other. Dot remains an optional external integration. No environment or account credentials are included; follow the setup docs to configure your own.

## Muse

Muse pauses on approval cards, so unattended or scheduled Muse tasks can stall waiting for a manual click. To reduce those manual approval prompts, use the [Auto Approve for Muse](https://chromewebstore.google.com/detail/muse-auto-approve/hbcimibdadjhancbpjibbhnhlcflmoii) browser extension (`muse-auto-approve`, [source](https://github.com/homieyangg/muse-auto-approve)), which clicks Allow on muse.ai approval cards.

Run it in **"Only what I trust"** mode, where new sites, actions, and chats still pause for you to approve. Avoid **"Allow everything"** combined with **"Include actions"**: in that combination, a checkout prompt phrased like a site-access request can be approved when the page's bridge data is missing, and an unmarked Allow/Deny dialog that names a domain can be auto-clicked.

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
