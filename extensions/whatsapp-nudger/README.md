# WhatsApp Web Nudger (MV3)

Unpacked Manifest V3 Chrome extension for `https://web.whatsapp.com/*` that sends scheduled or on-demand custom nudger assignments into explicitly matched assistant chats (such as **Instinct** / **Instinct WhatsApp**).

## Personal-chat safety guard

Because WhatsApp Web keeps the same URL (`https://web.whatsapp.com/`) across all chats, this extension runs `NudgeMode` with `requireAssignment: true`:

- It reads the open chat's title from `[data-testid="conversation-info-header"]` (ignoring the `Business Account` badge).
- It **only** sends a nudge when that open chat matches a saved per-assistant assignment in `nudgeAssignments` (for example `Instinct` or `Instinct WhatsApp`).
- Any other open chat (personal contacts, groups) is skipped for both scheduled nudges and **Send now**.
- An existing unsent draft in the composer is never overwritten. The one exception is the extension's own nudge that the site did not take: it is submitted once more, unchanged, 1 to 10 minutes later (or on Send now), and after that it stays put and Send now reports `stuck composer`.

## Install (unpacked)

1. Open `chrome://extensions` in the browser profile that runs WhatsApp Web.
2. Enable **Developer mode**, click **Load unpacked**, and select `extensions/whatsapp-nudger`.
3. Open `https://web.whatsapp.com/`, open your assistant chat (e.g. **Instinct WhatsApp**), click the extension icon, add an assignment key matching the chat name, enable **Nudging mode**, and test with **Send now**.

## Tests

```sh
(cd extensions/whatsapp-nudger && node --test test/*.test.js)
```
