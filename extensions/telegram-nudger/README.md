# Telegram Web Nudger (MV3)

Unpacked Manifest V3 Chrome extension for `https://web.telegram.org/*` that sends scheduled or on-demand custom nudger assignments into explicitly matched assistant chats (such as **Instinct**).

## Personal-chat safety guard

Because Telegram Web keeps the same origin (`https://web.telegram.org/`) across all chats, this extension runs `NudgeMode` with `requireAssignment: true` and `matchByTitleOnly: true`:

- It reads the open chat's title from `.chat-info .peer-title` (falling back to `.top .peer-title`), ignoring sidebar chatlist rows.
- It types into Telegram Web K's `.input-message-input[contenteditable="true"]` composer only when empty (existing drafts are never overwritten).
- It clicks only `button.btn-send:not(.record)` so it never triggers the voice-record button (`button.btn-send.record`).
- It **only** sends a nudge when that open chat matches a saved per-assistant assignment in `nudgeAssignments` (for example `Instinct`).
- Any other open chat (personal contacts, groups) is skipped for both scheduled nudges and **Send now**.

## Install (unpacked)

1. Open `chrome://extensions` in the browser profile that runs Telegram Web.
2. Enable **Developer mode**, click **Load unpacked**, and select `extensions/telegram-nudger`.
3. Open `https://web.telegram.org/k/`, open your assistant chat (e.g. **Instinct**), click the extension icon, add an assignment key matching the chat name, enable **Nudging mode**, and test with **Send now**.

## Tests

```sh
(cd extensions/telegram-nudger && node --test test/*.test.js)
```
