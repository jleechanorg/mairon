# Auto-approve Chrome extensions (MV3)

Four self-contained Manifest V3 extensions that click approval buttons on AI-agent
approval cards. Each lives in its own folder with its own `manifest.json`, icons,
`README.md`, tests and `package.sh`, and is loaded unpacked individually. None is
published to the Chrome Web Store. `extensions/` itself has no `manifest.json`, so it
is **not** a loadable extension; point **Load unpacked** at a child folder. Shared
install, update and safety notes also live in the
[root README](../README.md#auto-approver-chrome-extensions).

## Comparison

| Folder | Extension / version | Targets (match patterns) | What it approves | Detection | Popup | Settings |
|---|---|---|---|---|---|---|
| [`dot-auto-approve/`](dot-auto-approve/README.md) | Dot Auto-Approve 1.0.0 | `https://chatgpt.com/*`, `https://chat.openai.com/*` | ChatGPT Dot tool, connector and action approval cards | Semantic button-label + context matching | Yes | `enabled`, `mode` (`all` / `strict`), `preferAlways`, `cooldownMs` (default 1500 ms; range 250–60000) in `chrome.storage.sync` |
| [`duet-auto-approve/`](duet-auto-approve/README.md) | Duet Auto-Approve 1.0.0 | `https://claude.ai/*` | Claude / Claude Duet tool, connector, MCP and computer-use prompts, including **Allow for this chat** | Semantic button-label + context matching | Yes | `enabled`, `mode` (`all` / `strict`), `preferAlways`, `cooldownMs` (default 1500 ms; range 250–60000) in `chrome.storage.sync` |
| [`gemini-agent-auto-approve/`](gemini-agent-auto-approve/README.md) | Gemini Agent Auto-Approve 1.4.0 | `https://gemini.google.com/*` | Gemini Agent **Run Command** cards (clicks **Allow**) | Card text (`flagged as potentially unsafe` + `Run Command`) | Yes | Enabled checkbox, approval counter and Reset button; `gaaEnabled` and `gaaApprovedCount` in `chrome.storage.local` |
| [`muse-auto-approve/`](muse-auto-approve/README.md) | Muse Auto-Approve 2.0.0 | `https://muse.ai/*`, `https://*.muse.ai/*` | Muse approval cards, including connector actions and background approvals | Muse's markers (`data-testid`, `data-hatch-*`) plus a MAIN-world `bridge.js` reading React data and stamping `data-maa-*` | Yes | `enabled`, `mode` (`all` / `trusted`), `includeActions`, `preferAlways`, `openBackground`, trust lists `sites`, `chats`, `actions` in `chrome.storage.sync`; `allowOnce`, `maaDenyPatterns`, `maaApprovals` in `chrome.storage.local` |

## Per-extension summary

- **[Dot Auto-Approve](dot-auto-approve/README.md)** — Matches ChatGPT approval prompts
  semantically: an allow-type button (`Always allow`, `Allow once`, `Allow`, `Approve`,
  `Confirm`, …) paired with a deny/cancel button or explicit approval wording inside a
  dialog or compact card. With `preferAlways` on, clicks `Always allow`, then
  `Allow` / `Approve` / `Confirm`, then `Allow once`; with it off, clicks `Allow once`
  then `Allow` / `Approve` / `Confirm`, and never a persistent grant. Held cards
  (denylisted, strict-mode, disabled or no-safe-button) are marked
  `data-dot-auto-approve="held"` with `data-dot-auto-approve-reason`.
- **[Duet Auto-Approve](duet-auto-approve/README.md)** — Same architecture as Dot, adapted
  to `claude.ai`, adding Claude's session grant **Allow for this chat** between
  `Always allow` and `Allow once`; with `preferAlways` off it clicks `Allow once`, then
  `Allow` / `Approve` / `Confirm`, and never a persistent grant. Held cards carry
  `data-duet-auto-approve="held"` and a `data-duet-auto-approve-reason`.
- **[Gemini Agent Auto-Approve](gemini-agent-auto-approve/README.md)** — One script
  (`content.js`) finds Gemini Agent `Run Command` cards by their text
  (`flagged as potentially unsafe` + `Run Command`) and clicks **Allow** after checking
  the command against its denylist. Since 1.3.0 it also opens Activity panel **Needs
  approval** tasks when the open chat has no safe card left and the user is idle (8 s,
  with a 60 s per-task cooldown; 5 min after 3 failed opens). 1.4.0 adds a toolbar
  popup: an Enabled checkbox, the approvals-so-far counter and a Reset button, all
  backed by `chrome.storage.local` (`gaaEnabled`, `gaaApprovedCount`). The badge toggles
  the same flag. Held cards carry `data-gemini-agent-auto-approve="held"` and
  `data-gemini-agent-auto-approve-reason`.
- **[Muse Auto-Approve](muse-auto-approve/README.md)** — Behavioural clone of the installed
  *Auto Approve for Muse 1.6.0* extension: reuses Muse's own card markers and the 1.6.0
  storage layout (`chrome.storage.sync` settings, `allowOnce` / `maaDenyPatterns` /
  `maaApprovals` in `local`), adds a MAIN-world bridge, purchase holds and fresh-install
  defaults `mode: "all"` and `includeActions: true`. Disable the 1.6.0 store extension
  in the same profile. Purchase- and denylist-held cards carry
  `data-muse-auto-approve="held"` and `data-muse-auto-approve-reason`.

## Shared design notes

- **Detection.** Dot and Duet match semantically (allow-type labels plus approval-wording
  context; no site-specific test ids). Muse uses its own markers and React data via a
  MAIN-world bridge, with a text-rules fallback. Gemini matches card text directly
  (`flagged as potentially unsafe` + `Run Command`).
- **Denylist holds.** Dot and Duet hold cards mentioning purchases, billing,
  delete/reset, sign-out, revoke/disconnect, external sends, passwords/2FA/API keys or
  destructive shell/git commands. Muse holds purchases, `data-maa-deny` cards and
  destructive commands from configurable `maaDenyPatterns` (defaults include `rm -r`,
  `git reset --hard`, `git clean -f`, force-push, `mkfs`, `dd if=`, `DROP`/`TRUNCATE`).
  Gemini matches command text against `DENY_PATTERNS` (sudo, force-push,
  `git reset --hard`, destructive `gh`/`gcloud`/`kubectl`, SQL drop/truncate,
  shutdown/reboot, `curl | sh`, logout) plus a dangerous-`rm` guard outside `/tmp` and
  `/working_dir`. Cards held for review carry `data-dot-auto-approve="held"`,
  `data-duet-auto-approve="held"`, `data-gemini-agent-auto-approve="held"` or
  `data-muse-auto-approve="held"` plus a `-reason` attribute, and are left for a human.
- **Cooldown, dedup and badge.** Dot and Duet enforce a configurable global cooldown
  (default 1500 ms, 250–60000 allowed), a 6 s per-card dedup window, and a 3-attempt cap
  before a card is marked `gave-up`. Muse uses a 5 s approval dedup window, a 1 s settle
  window, and one click per combined card per round. Gemini clicks a card at most 3 times
  with a 4 s retry window, has no global cooldown, and stops retrying once a denylisted
  card is marked held. All four show a bottom-right, click-to-toggle badge
  (`Dot auto-approve: ON · N`, `Duet auto-approve: ON · N`, `Gemini auto-approve: ON · N`,
  `Muse auto-approve: ON · N`; `OFF` when disabled). Each extension writes badge
  properties only when their values change and ignores badge-only mutations in its
  observer, so the badge does not flash; Dot, Duet and Muse append `· held M` when cards
  are held, while Gemini's badge has no held suffix.
- **Shadow DOM.** Dot, Duet and Muse traverse open shadow roots. Gemini does not
  (no shadow-root traversal in its `content.js`).
- **Independence and shared source.** Each folder is standalone and loads unpacked on its
  own. `dot-auto-approve` and `duet-auto-approve` share one source of truth in
  [`shared/semantic-approver.js`](shared/semantic-approver.js): each keeps a small
  `approver.config.js` (name, marker, storage key, badge color, window prefix, Duet's
  extra rules) and `node extensions/shared/sync.js` compiles it with the shared module
  into that folder's `shared.js` (committed, so no build step is needed to load unpacked).
  Their `content.js` and `popup.js` are thin wiring, and their `package.sh` runs the
  sync step before tests and zip. `muse-auto-approve/shared.js` is its own copy and
  Gemini has no `shared.js`; neither uses `extensions/shared/`.

## Install (unpacked)

1. Open `chrome://extensions` in the browser profile that should run the extension.
2. Enable **Developer mode**, click **Load unpacked**, and select a child folder such as
   `extensions/dot-auto-approve` (the folder containing `manifest.json`).
3. Open the target site and confirm the bottom-right badge appears; click it to toggle.
4. Repeat per browser profile. For Muse, disable the 1.6.0 store extension first.

See the [root README](../README.md#auto-approver-chrome-extensions) for update steps.

## Package and test

Each `package.sh` builds a zip under the extension's `dist/` (git-ignored), except
Gemini, which writes to `<repo>/dist` by default (falling back to
`/tmp/gemini-agent-auto-approve-dist` if `dist/` is not writable). All four accept an
optional output directory as the first argument. Dot and Duet `package.sh` run
`node ../shared/sync.js` first so `shared.js` is regenerated from
`extensions/shared/` + `approver.config.js` before the tests and zip. Shared-module
tests: `node --test extensions/shared/test/*.test.js`. Run from the repository root:

| Extension | Test | Package |
|---|---|---|
| dot | `(cd extensions/dot-auto-approve && node --test test/*.test.mjs)` | `(cd extensions/dot-auto-approve && ./package.sh)` — runs tests, writes `dist/dot-auto-approve-1.0.0.zip` |
| duet | `(cd extensions/duet-auto-approve && node --test test/*.test.mjs)` | `(cd extensions/duet-auto-approve && ./package.sh)` — runs tests, writes `dist/duet-auto-approve-1.0.0.zip` |
| gemini | `(cd extensions/gemini-agent-auto-approve && node --test)` | `(cd extensions/gemini-agent-auto-approve && ./package.sh)` — does not run tests, writes `<repo>/dist/gemini-agent-auto-approve-1.4.0.zip` (or the `/tmp/gemini-agent-auto-approve-dist` fallback) |
| muse | `(cd extensions/muse-auto-approve && node --test test/*.test.js)` | `(cd extensions/muse-auto-approve && ./package.sh)` — runs tests, writes `dist/muse-auto-approve-2.0.0.zip` |

Headless-Chrome fixture tests are skipped when no Chrome/Chromium binary is found
(override with `CHROME_BIN=/path/to/chrome`); unit tests still run.
