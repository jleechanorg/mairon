'use strict';

// Duet Auto-Approve 1.0.0 content script (isolated world) for claude.ai (Claude / Claude Duet).
// Semantic detection, decision rules, cooldown/dedup and the badge runtime live in
// extensions/shared/semantic-approver.js and are compiled into shared.js by
// node extensions/shared/sync.js. This file only wires this extension's config to the runtime.
(() => {
  const API = typeof SemanticApprover !== 'undefined' ? SemanticApprover : null;
  const D = typeof DAA !== 'undefined' ? DAA : null;
  if (!API || !D) return;
  API.mountContentScript(D);
})();
