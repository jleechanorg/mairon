'use strict';

// Per-extension configuration for Duet Auto-Approve. The shared rules, content runtime
// and popup wiring live in extensions/shared/semantic-approver.js; run
// `node extensions/shared/sync.js` after editing this file to regenerate shared.js.
module.exports = {
  version: '1.2.0',
  name: 'Duet',
  marker: 'duet-auto-approve',
  storageKey: 'duaApprovals',
  badgeColor: 'rgb(193, 95, 60)',
  windowPrefix: '__duetAutoApprove',
  rules: {
    // Claude's session-scoped grant: persistent for this chat, but narrower than "Always allow".
    chat: /^(allow for this (chat|conversation|session|task)|allow (in|during) this (chat|conversation|session|task)|allow for (the )?(chat|conversation|session))$/i,
    allowExtra: ['allow tool', 'allow claude'],
    approvalContextExtra: ['\\bmcp\\b', 'computer use', 'use (this |the )?(tool|connector|integration)', 'permission to'],
  },
  // Strict scope: only the real Claude Duet conversation, never claude.ai/chat, claude.ai/code, or embedded Message Claude Code views.
  allowedOrigins: ['https://claude.ai'],
  allowedPathPattern: /^\/duet\/?$/i,
  composerSelectors: ['textarea[aria-label="Message Claude Duet"]'],
  creditCheck: true,
};
