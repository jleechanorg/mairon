'use strict';

// Duet Auto-Approve popup wiring. Settings shape and rules come from DAA (shared.js);
// the popup UI behaviour is the shared initPopup runtime in extensions/shared/semantic-approver.js.
(() => {
  const API = typeof SemanticApprover !== 'undefined' ? SemanticApprover : null;
  const D = typeof DAA !== 'undefined' ? DAA : null;
  if (!API || !D) return;
  API.initPopup(D);
})();
