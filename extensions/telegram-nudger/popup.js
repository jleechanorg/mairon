'use strict';

(() => {
  const ver = document.getElementById('ver');
  if (ver && typeof chrome !== 'undefined' && chrome.runtime && chrome.runtime.getManifest) {
    ver.textContent = 'v' + chrome.runtime.getManifest().version;
  }
  if (typeof NudgeMode !== 'undefined' && NudgeMode) NudgeMode.attachPopup({ skipUrlPrefill: true });
  const cb = document.getElementById('tgAutoApproveEnabled');
  const cnt = document.getElementById('tgAutoApprovedCount');
  const store = (typeof chrome !== 'undefined' && chrome.storage && chrome.storage.local) ? chrome.storage.local : null;
  if (!store) return;
  const render = (raw) => {
    if (cb) cb.checked = raw.tgAutoApproveEnabled !== false;
    if (cnt) cnt.textContent = 'Auto-approved: ' + (Number(raw.tgAutoApprovedCount) || 0);
  };
  store.get({ tgAutoApproveEnabled: true, tgAutoApprovedCount: 0 }, render);
  if (cb) cb.addEventListener('change', () => store.set({ tgAutoApproveEnabled: !!cb.checked }));
  if (chrome.storage.onChanged && chrome.storage.onChanged.addListener) {
    chrome.storage.onChanged.addListener((ch, area) => {
      if (area !== 'local') return;
      if (ch.tgAutoApproveEnabled && cb) cb.checked = ch.tgAutoApproveEnabled.newValue !== false;
      if (ch.tgAutoApprovedCount && cnt) cnt.textContent = 'Auto-approved: ' + (Number(ch.tgAutoApprovedCount.newValue) || 0);
    });
  }
})();
