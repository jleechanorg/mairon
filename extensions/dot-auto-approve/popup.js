'use strict';
(() => {
  const D = DAA.SETTINGS_DEFAULTS;
  const $ = id => document.getElementById(id);
  $('ver').textContent = 'v' + DAA.VERSION;
  function render(s) {
    $('enabled').checked = !!s.enabled;
    $('preferAlways').checked = !!s.preferAlways;
    $('cooldownMs').value = String(s.cooldownMs);
    for (const r of document.querySelectorAll('input[name="mode"]')) r.checked = r.value === s.mode;
  }
  const load = () => chrome.storage.sync.get(null, raw => render(DAA.sanitizeSettings({ ...D, ...raw })));
  load();
  chrome.storage.local.get({ daaApprovals: 0 }, l => { $('status').textContent = 'Approvals so far: ' + (Number(l.daaApprovals) || 0); });
  for (const k of ['enabled', 'preferAlways']) $(k).addEventListener('change', () => chrome.storage.sync.set({ [k]: $(k).checked }));
  $('cooldownMs').addEventListener('change', () => {
    const s = DAA.sanitizeSettings({ cooldownMs: Number($('cooldownMs').value) });
    $('cooldownMs').value = String(s.cooldownMs);
    chrome.storage.sync.set({ cooldownMs: s.cooldownMs });
  });
  for (const r of document.querySelectorAll('input[name="mode"]')) r.addEventListener('change', () => { if (r.checked) chrome.storage.sync.set({ mode: r.value }); });
  chrome.storage.onChanged.addListener((ch, area) => {
    if (area === 'sync') load();
    if (area === 'local' && ch.daaApprovals) $('status').textContent = 'Approvals so far: ' + (Number(ch.daaApprovals.newValue) || 0);
  });
})();
