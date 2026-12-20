'use strict';

// Gemini Agent Auto-Approve popup wiring. State lives in chrome.storage.local
// (gaaEnabled, gaaApprovedCount); the floating badge reads the same keys.
(() => {
  const $ = id => document.getElementById(id);
  const MANIFEST = chrome.runtime.getManifest();
  $('ver').textContent = 'v' + MANIFEST.version;

  function renderEnabled(enabled) {
    $('enabled').checked = enabled !== false;
  }
  function renderCount(count) {
    $('status').textContent = 'Approvals so far: ' + (Number(count) || 0);
  }

  chrome.storage.local.get({ gaaEnabled: true, gaaApprovedCount: 0 }, r => {
    renderEnabled(r.gaaEnabled);
    renderCount(r.gaaApprovedCount);
  });
  $('enabled').addEventListener('change', () => chrome.storage.local.set({ gaaEnabled: $('enabled').checked }));
  $('reset').addEventListener('click', () => chrome.storage.local.set({ gaaApprovedCount: 0 }));

  chrome.storage.onChanged.addListener((ch, area) => {
    if (area !== 'local') return;
    if (ch.gaaEnabled) renderEnabled(ch.gaaEnabled.newValue);
    if (ch.gaaApprovedCount) renderCount(ch.gaaApprovedCount.newValue);
  });
  if (typeof NudgeMode !== 'undefined' && NudgeMode) NudgeMode.attachPopup();
})();
