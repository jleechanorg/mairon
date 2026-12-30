'use strict';

// Duet Auto-Approve popup wiring. Settings shape and rules come from DAA (shared.js);
// the popup UI behaviour is the shared initPopup runtime in extensions/shared/semantic-approver.js.
(() => {
  const API = typeof SemanticApprover !== 'undefined' ? SemanticApprover : null;
  const D = typeof DAA !== 'undefined' ? DAA : null;
  if (!API || !D) return;
  API.initPopup(D);
})();

// Responses stay in this popup. A slow or discarded tab must not block another.
(async () => {
  const summary = document.getElementById('taskSummary');
  const list = document.getElementById('taskLinks');
  const tasks = new Set(), counts = new Set(), pending = [];
  const add = result => {
    if (!result) return;
    if (Number.isInteger(result.reported)) counts.add(result.reported);
    if (Number.isInteger(result.pending)) pending.push(result.pending);
    for (const {href, title} of result.tasks) {
      if (tasks.has(href)) continue;
      tasks.add(href);
      const item = document.createElement('li');
      const link = document.createElement('a');
      link.href = href;
      link.target = '_blank';
      link.rel = 'noopener';
      link.textContent = title;
      item.appendChild(link);
      list.appendChild(item);
    }
    summary.textContent = [
      counts.size ? 'Needs input reported: ' + [...counts].join(' / ') : 'Duet total unavailable',
      tasks.size + ' distinct task links found',
      pending.length ? 'Permission cards per tab: ' + pending.join(', ') : 'Permission count unavailable',
    ].join(' · ');
  };
  summary.textContent = 'No Duet tab has responded yet. Open or reload Duet.';
  for (const tab of await chrome.tabs.query({})) {
    if (tab.discarded || tab.incognito !== chrome.extension.inIncognitoContext) continue;
    chrome.tabs.sendMessage(tab.id, {type: 'duet:tasks'}).then(add, () => {});
  }
})().catch(() => {
  document.getElementById('taskSummary').textContent = 'Duet task scan unavailable.';
});
