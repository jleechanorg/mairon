'use strict';

// WhatsApp Web Nudger 1.0.0 content script (isolated world) for web.whatsapp.com.
// Safety invariant: ONLY nudges chats whose active header title matches a saved
// per-assistant assignment (requireAssignment: true), so personal WhatsApp chats
// are never nudged accidentally.
(() => {
  const VERSION = '1.0.0';
  const MARKER = 'whatsapp-nudger';
  const BADGE_VALUES_IGNORED = /^(business account|online|typing\.\.\.|last seen.*|click here for contact info)$/i;
  const COMPOSER_SELECTORS = [
    '[data-testid="conversation-compose-box-input"]',
    '#main footer div[contenteditable="true"]',
    'footer div[contenteditable="true"]',
  ];
  const SEND_SELECTORS = [
    'footer button[aria-label="Send"]',
    'button[aria-label="Send"]',
    '#main footer span[data-icon="send"]',
  ];

  // Read the active WhatsApp conversation title. Prefer [data-testid="conversation-info-header"]
  // because generic header span[title] matches the "Business Account" badge on business chats.
  function activeChatTitle(doc) {
    const d = doc || (typeof document !== 'undefined' ? document : null);
    if (!d) return '';
    const infoHeader = d.querySelector && d.querySelector('[data-testid="conversation-info-header"]');
    if (infoHeader) {
      const firstLine = String(infoHeader.innerText || infoHeader.textContent || '')
        .split('\n')
        .map((s) => s.trim())
        .find((s) => s && !BADGE_VALUES_IGNORED.test(s));
      if (firstLine) return firstLine;
    }
    const fallback = d.querySelectorAll
      ? [...d.querySelectorAll('#main header [role="button"] span[dir="auto"], #main header h1, #main header h2')]
      : [];
    for (const el of fallback) {
      const t = String(el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
      if (t && !BADGE_VALUES_IGNORED.test(t)) return t;
    }
    return '';
  }

  const api = { VERSION, MARKER, COMPOSER_SELECTORS, SEND_SELECTORS, activeChatTitle };
  if (typeof module !== 'undefined' && module.exports && typeof window === 'undefined') {
    module.exports = api;
    return;
  }
  if (typeof document === 'undefined' || typeof window === 'undefined') return;

  const RT = (typeof ApprovalRuntime !== 'undefined' && ApprovalRuntime) || null;
  const N = (typeof NudgeMode !== 'undefined' && NudgeMode) || null;
  if (!N) return;

  const generation = RT
    ? RT.createGeneration({
        genKey: '__whatsappNudgerGen',
        cleanupKey: '__whatsappNudgerCleanup',
        versionKey: '__whatsappNudgerVersion',
        version: VERSION,
      })
    : { gen: 1, superseded: () => false, setCleanup: (fn) => { window.__whatsappNudgerCleanup = fn; } };

  const nudge = N.attachContentScript({
    marker: MARKER,
    composerSelectors: COMPOSER_SELECTORS,
    sendButtonSelectors: SEND_SELECTORS,
    requireAssignment: true,
    matchByTitleOnly: true,
    getTitle: () => activeChatTitle(document),
    getTargetKey: (ctx) => (ctx && ctx.title ? 'whatsapp:' + ctx.title : ''),
  });

  const store = (typeof chrome !== 'undefined' && chrome.storage) ? chrome.storage : null;
  let settings = N.sanitize(N.DEFAULTS);

  const badgeApi = RT
    ? RT.createBadge({
        id: MARKER + '-badge',
        marker: MARKER,
        title: 'WhatsApp Web Nudger v' + VERSION + ': click to toggle nudging',
        prefix: 'WhatsApp nudger: ',
        version: VERSION,
        color: 'rgb(37, 211, 102)',
        onToggle: () => {
          if (generation.superseded()) return;
          settings.enabled = !settings.enabled;
          if (store && store[N.STORAGE_AREA]) {
            try { store[N.STORAGE_AREA].set({ [N.KEYS.enabled]: settings.enabled }); } catch (_) {}
          }
          renderBadge();
        },
      })
    : null;

  function renderBadge() {
    if (!badgeApi || generation.superseded()) return;
    const chat = activeChatTitle(document);
    const matched = chat ? N.resolveAssignment(settings, { url: '', title: chat, targetKey: 'whatsapp:' + chat, exactMatch: true }) : null;
    badgeApi.render({
      enabled: settings.enabled,
      count: Object.keys(settings.assignments || {}).length,
      lastAction: matched ? ('matched: ' + matched.key) : (chat ? ('unmatched chat: ' + chat) : 'no open chat'),
      version: VERSION,
    });
  }

  let statusInterval = null;
  function cleanup() {
    if (statusInterval) { clearInterval(statusInterval); statusInterval = null; }
    if (badgeApi) badgeApi.destroy();
    if (nudge) { try { nudge.stop(); } catch (_) {} }
  }
  generation.setCleanup(cleanup);

  if (store && store[N.STORAGE_AREA]) {
    Promise.resolve(store[N.STORAGE_AREA].get(N.toStorage(N.DEFAULTS)))
      .then((raw) => { settings = N.fromStorage(raw); renderBadge(); })
      .catch(() => renderBadge());
    if (store.onChanged && store.onChanged.addListener) {
      store.onChanged.addListener((ch, area) => {
        if (area !== N.STORAGE_AREA) return;
        if (ch[N.KEYS.enabled] || ch[N.KEYS.assignments] || ch[N.KEYS.customMessage]) {
          const next = { ...settings };
          if (ch[N.KEYS.enabled]) next.enabled = ch[N.KEYS.enabled].newValue;
          if (ch[N.KEYS.assignments]) next.assignments = ch[N.KEYS.assignments].newValue;
          if (ch[N.KEYS.customMessage]) next.customMessage = ch[N.KEYS.customMessage].newValue;
          settings = N.sanitize(next);
          renderBadge();
        }
      });
    }
  }
  statusInterval = setInterval(renderBadge, 2000);
  renderBadge();
})();
