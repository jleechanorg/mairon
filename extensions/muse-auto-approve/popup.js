'use strict';
(() => {
  const D = MAA.SETTINGS_DEFAULTS;
  const $ = id => document.getElementById(id);
  document.getElementById('ver').textContent = 'v' + MAA.VERSION;
  const boxes = ['enabled', 'includeActions', 'preferAlways', 'openBackground'];
  function render(s) {
    for (const k of boxes) $(k).checked = !!s[k];
    for (const r of document.querySelectorAll('input[name="mode"]')) r.checked = r.value === s.mode;
  }
  chrome.storage.sync.get(null, raw => render(MAA.sanitizeSettings({ ...D, ...raw })));
  chrome.storage.local.get({ maaApprovals: 0 }, l => { $('status').textContent = 'Approvals so far: ' + (Number(l.maaApprovals) || 0); });
  for (const k of boxes) $(k).addEventListener('change', () => chrome.storage.sync.set({ [k]: $(k).checked }));
  for (const r of document.querySelectorAll('input[name="mode"]')) r.addEventListener('change', () => { if (r.checked) chrome.storage.sync.set({ mode: r.value }); });
  chrome.storage.onChanged.addListener((ch, area) => { if (area === 'sync') chrome.storage.sync.get(null, raw => render(MAA.sanitizeSettings({ ...D, ...raw }))); });
  if (typeof NudgeMode !== 'undefined' && NudgeMode) NudgeMode.attachPopup();
})();
