'use strict';

// Telegram Web Nudger 1.0.0 content script (isolated world) for web.telegram.org.
// Safety invariant: ONLY nudges chats whose active header title matches a saved
// per-assistant assignment (requireAssignment: true, matchByTitleOnly: true),
// so personal Telegram chats are never nudged accidentally.
// Verified live Telegram Web K selectors:
// - Header title: .chat-info .peer-title (fallback .top .peer-title; ignores sidebar rows)
// - Composer: .input-message-input[contenteditable="true"]
// - Send button: button.btn-send:not(.record) (never clicks voice-record button.btn-send.record)
(() => {
  const VERSION = '1.0.0';
  const MARKER = 'telegram-nudger';
  const HEADER_TITLE_SELECTORS = [
    '.chat-info .peer-title',
    '.top .peer-title',
  ];
  const SIDEBAR_EXCLUDE_SELECTOR = '.chatlist, .sidebar-left, .sidebar, #folders-tabs, .chatlist-chat, .dialogs';
  const COMPOSER_SELECTORS = [
    '.input-message-input[contenteditable="true"]',
  ];
  const SEND_SELECTORS = [
    'button.btn-send:not(.record)',
  ];

  // Read the active Telegram Web K conversation title from the open chat header,
  // ignoring sidebar chatlist rows that also render .peer-title.
  function activeChatTitle(doc) {
    const d = doc || (typeof document !== 'undefined' ? document : null);
    if (!d) return '';
    for (const sel of HEADER_TITLE_SELECTORS) {
      const nodes = d.querySelectorAll
        ? [...d.querySelectorAll(sel)]
        : (d.querySelector && d.querySelector(sel) ? [d.querySelector(sel)] : []);
      for (const el of nodes) {
        if (!el) continue;
        if (typeof el.closest === 'function' && el.closest(SIDEBAR_EXCLUDE_SELECTOR)) continue;
        const t = String(el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
        if (t) return t;
      }
    }
    return '';
  }

  const api = {
    VERSION,
    MARKER,
    HEADER_TITLE_SELECTORS,
    SIDEBAR_EXCLUDE_SELECTOR,
    COMPOSER_SELECTORS,
    SEND_SELECTORS,
    activeChatTitle,
  };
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
        genKey: '__telegramNudgerGen',
        cleanupKey: '__telegramNudgerCleanup',
        versionKey: '__telegramNudgerVersion',
        version: VERSION,
      })
    : { gen: 1, superseded: () => false, setCleanup: (fn) => { window.__telegramNudgerCleanup = fn; } };

  const nudge = N.attachContentScript({
    marker: MARKER,
    composerSelectors: COMPOSER_SELECTORS,
    sendButtonSelectors: SEND_SELECTORS,
    requireAssignment: true,
    matchByTitleOnly: true,
    getTitle: () => activeChatTitle(document),
    getTargetKey: (ctx) => (ctx && ctx.title ? 'telegram:' + ctx.title : ''),
  });

  const store = (typeof chrome !== 'undefined' && chrome.storage) ? chrome.storage : null;
  let settings = N.sanitize(N.DEFAULTS);

  const badgeApi = RT
    ? RT.createBadge({
        id: MARKER + '-badge',
        marker: MARKER,
        title: 'Telegram Web Nudger v' + VERSION + ': click to toggle nudging',
        prefix: 'Telegram nudger: ',
        version: VERSION,
        color: 'rgb(36, 161, 222)',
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
    const matched = chat ? N.resolveAssignment(settings, { url: '', title: chat }) : null;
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
