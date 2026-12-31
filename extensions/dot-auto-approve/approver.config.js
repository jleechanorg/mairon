'use strict';

// Per-extension configuration for Dot Auto-Approve. The shared rules, content runtime
// and popup wiring live in extensions/shared/semantic-approver.js; run
// `node extensions/shared/sync.js` after editing this file to regenerate shared.js.
module.exports = {
  version: '1.1.0',
  name: 'Dot',
  marker: 'dot-auto-approve',
  storageKey: 'daaApprovals',
  badgeColor: 'rgb(16, 163, 127)',
  windowPrefix: '__dotAutoApprove',
  // Dot uses the base labels/context and base order: Always allow -> Allow -> Allow once.
  rules: {},
  // Nudge message tells Dot to delegate to 6 internal workers instead of working itself.
  workers: 6,
  // Strict URL scope: only ChatGPT Dot pages, never normal /c/* chats or billing/settings pages.
  allowedOrigins: ['https://chatgpt.com', 'https://chat.openai.com'],
  allowedPathPattern: /^\/dots(?:\/|$)/i,
  requireNudgeAssignment: true,
};
