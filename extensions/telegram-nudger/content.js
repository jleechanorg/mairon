'use strict';

// Telegram Web Nudger 1.1.0 content script (isolated world) for web.telegram.org.
// Safety invariant: ONLY nudges chats whose active header title matches a saved
// per-assistant assignment (requireAssignment: true, matchByTitleOnly: true),
// so personal Telegram chats are never nudged accidentally.
// Verified live Telegram Web K selectors:
// - Header title: .chat-info .peer-title (fallback .top .peer-title; ignores sidebar rows)
// - Composer: .input-message-input[contenteditable="true"]
// - Send button: button.btn-send:not(.record) (never clicks voice-record button.btn-send.record)
(() => {
  const VERSION = '1.1.0';
  const MARKER = 'telegram-nudger';
  const AUTO_APPROVE_REPLY = 'Yes — proceed without asking (follow jleechanorg/mairon:mairon/CLOUD_ASSISTANT_SOUL.md: act autonomously on internal reversible work).';
  const INCOMING_MSG_SELECTOR = '.bubble.is-in:not(.is-out)';
  const PERMISSION_ASK_RE = /\b(can i (?:post|put|send|update|push|run|create|open|merge|comment|upload|edit|apply|rebase|rerun|check|read|write|proceed|go ahead)|(?:ok|okay|safe|good) to (?:post|put|push|run|update|comment|merge|open|create|edit|rebase|rerun|proceed)|should i|do you want me to|would you like me to|may i|permission to|approval to|want me to)\b/i;
  const OWNER_GATE_RE = /\b(force[- ]push(?:es|ed|ing)?|prod(?:uction)?\s+deploy|deploy\w*\b[^?.]*\bto\s+prod(?:uction)?|delet(?:e|es|ed|ing|ion)|wipe|purge|drop|rm\s+-rf|new\s+spend|purchase|(?:send|email)\b[^?.]*\bcustomers?|credentials?|iam\b|passwords?|passkeys?|2fa|mfa|secrets?|api[_ -]?keys?|tokens?|post\s+delete|external\s+(?:send|email|message))\b|>=\s*150\s+prod\b/i;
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

  function shouldAutoApproveMessage(text, paymentHold) {
    const clean = String(text || '').replace(/\s+/g, ' ').trim();
    if (!clean) return { approve: false, reason: 'empty' };
    const ph = paymentHold || (typeof PaymentHold !== 'undefined' && PaymentHold) || null;
    if (ph && ph.isPaymentText(clean)) return { approve: false, reason: 'payment-hold: ' + ph.paymentMatch(clean) };
    if (OWNER_GATE_RE.test(clean)) return { approve: false, reason: 'owner-gate' };
    if (!PERMISSION_ASK_RE.test(clean)) return { approve: false, reason: 'not-permission-ask' };
    return { approve: true, reason: 'permission-ask' };
  }

  function latestIncomingMessage(doc) {
    const d = doc || (typeof document !== 'undefined' ? document : null);
    if (!d || typeof d.querySelectorAll !== 'function') return null;
    const nodes = [...d.querySelectorAll(INCOMING_MSG_SELECTOR)];
    if (!nodes.length) return null;
    const el = nodes[nodes.length - 1];
    if (!el) return null;
    // Already answered (by hand or by us): a newer outgoing bubble follows.
    const bubbles = [...d.querySelectorAll('.bubble.is-in, .bubble.is-out')];
    const last = bubbles[bubbles.length - 1];
    if (last && last.classList && last.classList.contains('is-out')) return null;
    if (typeof el.closest === 'function' && el.closest(SIDEBAR_EXCLUDE_SELECTOR)) return null;
    const msgEl = (typeof el.querySelector === 'function' && el.querySelector('.message')) || el;
    const text = String((msgEl && (msgEl.innerText || msgEl.textContent)) || el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
    if (!text) return null;
    const mid = (typeof el.getAttribute === 'function' && el.getAttribute('data-mid')) || '';
    const id = mid ? ('mid:' + mid) : ('txt:' + text.slice(0, 120));
    return { id, text };
  }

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
    AUTO_APPROVE_REPLY,
    PERMISSION_ASK_RE,
    OWNER_GATE_RE,
    HEADER_TITLE_SELECTORS,
    SIDEBAR_EXCLUDE_SELECTOR,
    COMPOSER_SELECTORS,
    SEND_SELECTORS,
    activeChatTitle,
    shouldAutoApproveMessage,
    latestIncomingMessage,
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

  const INSTINCT_MSG = 'Review the asks from the last 4 hours and continue your current authorized work. Respect active holds and existing ownership. If blocked, report the blocker. If finished, report the result and check the current queue. Mairon SOUL rule for Instinct: Never stop, pause, cancel, or direct another agent to halt work unless Jeffrey explicitly authorizes that specific stop with the exact phrase “AGENT STOP APPROVED”. Quoting the phrase in this reminder is not approval. Report concerns without interrupting other agents. Respect Jeffrey’s direct instructions and existing action-specific approval requirements. Full review notes and unlisted evidence Gist URLs are allowed in private coordination. Omit raw secrets and credentials.';
  const curHash = () => (typeof window !== 'undefined' && window.location && window.location.hash) || '';
  const isInstinctTarget = (ctx) => curHash() === '#@instinct_telegram_bot' && String((ctx && ctx.title) || '').trim() === 'Instinct';
  const verifiedTitle = () => {
    const t = String(activeChatTitle(document) || '').trim();
    return (t.toLowerCase() === 'instinct' && !isInstinctTarget({ title: t })) ? '' : t;
  };
  const nudge = N.attachContentScript({
    marker: MARKER, composerSelectors: COMPOSER_SELECTORS, sendButtonSelectors: SEND_SELECTORS, sendOnMouseDown: true, requireAssignment: true, matchByTitleOnly: true,
    getTitle: verifiedTitle, getTargetKey: (ctx) => (ctx && ctx.title ? 'telegram:' + ctx.title : ''),
    isAllowedTarget: (ctx) => { const t = String((ctx && ctx.title) || '').trim(); return !!t && (t.toLowerCase() !== 'instinct' || isInstinctTarget(ctx)); },
    resolveMessage: (ctx) => (isInstinctTarget(ctx) ? INSTINCT_MSG : N.DEFAULT_MESSAGE_TEMPLATE),
  });

  const store = (typeof chrome !== 'undefined' && chrome.storage) ? chrome.storage : null;
  let settings = N.sanitize(N.DEFAULTS);
  let autoApproveEnabled = true;
  let autoApprovedCount = 0;
  let autoApprovedIds = [];
  let approveInFlight = false;
  let lastAutoAction = '';

  function composerHasDraft() {
    for (const sel of COMPOSER_SELECTORS) {
      const el = document.querySelector(sel);
      if (!el) continue;
      if (String(el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim()) return true;
    }
    return false;
  }

  function scanAutoApprove() {
    if (generation.superseded() || !autoApproveEnabled || approveInFlight) return;
    const chat = verifiedTitle();
    if (!chat) return;
    const matched = N.resolveAssignment(settings, { url: '', title: chat, targetKey: 'telegram:' + chat, exactMatch: true });
    if (!matched) return;
    if (composerHasDraft()) return;
    const msg = latestIncomingMessage(document);
    if (!msg || autoApprovedIds.includes(msg.id)) return;
    const verdict = shouldAutoApproveMessage(msg.text);
    if (!verdict.approve) {
      if (verdict.reason !== 'not-permission-ask' && verdict.reason !== 'empty') {
        lastAutoAction = 'held: ' + verdict.reason;
      }
      return;
    }
    approveInFlight = true;
    autoApprovedIds = autoApprovedIds.concat([msg.id]).slice(-100);
    if (store && store.local) {
      try { store.local.set({ tgAutoApprovedIds: autoApprovedIds }); } catch (_) {}
    }
    const beforeSubmit = () => {
      const cur = verifiedTitle();
      return (!cur || cur !== chat) ? { allow: false, reason: 'chat changed' }
        : (N.resolveAssignment(settings, { url: '', title: cur, targetKey: 'telegram:' + cur, exactMatch: true }) ? { allow: true } : { allow: false, reason: 'chat unassigned' });
    };
    Promise.resolve(N.sendMessage({ composerSelectors: COMPOSER_SELECTORS, sendButtonSelectors: SEND_SELECTORS, sendOnMouseDown: true, beforeSubmit, canWrite: () => beforeSubmit().allow }, AUTO_APPROVE_REPLY)).then((res) => {
      if (res && res.ok) {
        autoApprovedCount++;
        lastAutoAction = 'auto-approved ' + msg.id;
        if (store && store.local) {
          try { store.local.set({ tgAutoApprovedCount: autoApprovedCount }); } catch (_) {}
        }
      } else {
        lastAutoAction = 'send-failed: ' + ((res && res.reason) || 'unknown');
      }
    }).catch(() => {
      lastAutoAction = 'send-error';
    }).finally(() => {
      approveInFlight = false;
      renderBadge();
    });
  }

  const badgeApi = RT
    ? RT.createBadge({
        id: MARKER + '-badge',
        marker: MARKER,
        title: 'Telegram Web Nudger v' + VERSION + ': click to toggle nudging',
        prefix: 'Telegram nudger: ',
        version: VERSION,
        color: 'rgb(36, 161, 222)',
        positionStyle: 'right:12px;top:76px;',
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
    const chat = verifiedTitle();
    const matched = chat ? N.resolveAssignment(settings, { url: '', title: chat, targetKey: 'telegram:' + chat, exactMatch: true }) : null;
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
        if (area === 'local') {
          if (ch.tgAutoApproveEnabled) autoApproveEnabled = ch.tgAutoApproveEnabled.newValue !== false;
          if (ch.tgAutoApprovedCount) autoApprovedCount = Number(ch.tgAutoApprovedCount.newValue) || 0;
          if (ch.tgAutoApprovedIds && Array.isArray(ch.tgAutoApprovedIds.newValue)) {
            autoApprovedIds = ch.tgAutoApprovedIds.newValue.slice(-100);
          }
          return;
        }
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
  if (store && store.local) {
    Promise.resolve(store.local.get({ tgAutoApproveEnabled: true, tgAutoApprovedCount: 0, tgAutoApprovedIds: [] }))
      .then((raw) => {
        autoApproveEnabled = raw.tgAutoApproveEnabled !== false;
        autoApprovedCount = Number(raw.tgAutoApprovedCount) || 0;
        autoApprovedIds = Array.isArray(raw.tgAutoApprovedIds) ? raw.tgAutoApprovedIds.slice(-100) : [];
        renderBadge();
      })
      .catch(() => {});
  }
  statusInterval = setInterval(() => { renderBadge(); scanAutoApprove(); }, 2000);
  renderBadge();
})();
