'use strict';

// GENERATED FILE - do not edit by hand.
// Source: extensions/shared/semantic-approver.js + extensions/duet-auto-approve/approver.config.js
// Regenerate with: node extensions/shared/sync.js

// Shared semantic auto-approve core for Dot and Duet Auto-Approve 1.0.0.
// Pure rules factory plus the content-script runtime and popup wiring.
// Classic script: exposes SemanticApprover on globalThis and module.exports for node --test.
const SemanticApprover = (() => {
  const VERSION = '1.0.0';
  const SETTINGS_DEFAULTS = {
    enabled: true,
    mode: 'all',          // 'all' = approve safe approval cards; 'strict' = only cards with explicit approval wording
    preferAlways: true,   // click "Always allow" (or Duet's "Allow for this chat") when the card offers it
    cooldownMs: 1500,     // minimum gap between two automatic clicks anywhere on the page
  };
  const LIMITS = { cooldownMin: 250, cooldownMax: 60000 };

  const INVISIBLE_RE = /[\u200b-\u200f\u2060\u2066-\u2069\ufeff]/g;
  function cleanText(text) {
    return String(text == null ? '' : text).replace(INVISIBLE_RE, '').replace(/\s+/g, ' ').trim();
  }
  // Button labels can carry keyboard hints or trailing punctuation ("Confirm ⏎").
  function cleanLabel(text) {
    return cleanText(text).replace(/[\u21b5\u23ce\u2318\u2303\u21e7\u2325]/g, '').replace(/\s+/g, ' ').replace(/[.!]+$/, '').trim();
  }
  // Stable per-card key: card text without button labels, whitespace-normalized.
  function cardKey(cardText) {
    return cleanText(cardText).toLowerCase().slice(0, 400);
  }

  const ALWAYS_RE = /^(always allow|allow always|always approve|always permit|always confirm|always|remember( and allow)?)$/i;
  const ONCE_RE = /^(allow once|approve once|allow this time|allow this once|only this time|just this once|once)$/i;
  const WEAK_RE = /^(continue|proceed|run|run command|run anyway|yes|ok|okay|submit)$/i;
  const DENY_RE = /^(deny|decline|reject|cancel|not now|no|nope|don['\u2019]?t allow|do not allow|skip|dismiss|deny once|always deny|never allow|block|close|stop)$/i;

  // Base approve-label alternatives shared by Dot and Duet; extensions can append via rules.allowExtra.
  const ALLOW_LABEL_PARTS = [
    'allow', 'approve', 'confirm', 'authorize', 'authorise', 'grant( access)?', 'accept',
    'yes,? (allow|approve|confirm|continue)', 'allow access', 'approve action', 'confirm action', 'allow action',
  ];

  // Base card-text alternatives shared by Dot, Duet, and Gemini via ApprovalRuntime when loaded.
  const APPROVAL_CONTEXT_PARTS = (typeof ApprovalRuntime !== 'undefined' && ApprovalRuntime && Array.isArray(ApprovalRuntime.APPROVAL_CONTEXT_PARTS))
    ? ApprovalRuntime.APPROVAL_CONTEXT_PARTS
    : [
      'approv', 'permission', 'allow .{0,60}(to|access)', 'wants? to', 'would like to', 'is asking',
      'asks? (for|to)', 'request(s|ing)? (access|permission|approval)',
      'confirm (this |the )?(action|request|tool|command|operation)', 'connector', 'connect to',
      'authori[sz]e', 'grant', 'access to', 'tool call', 'run (this )?command', 'execute', 'do you want',
      'let .{0,40} (use|access|run|connect)', 'needs? (your )?(approval|permission)', 'elicitation',
      'turn on network access', 'enable network access', 'network access for remote computer',
    ];

  // options: { name, marker, storageKey, badgeColor, windowPrefix, rules }
  // rules: optional { chat: RegExp, allowExtra: string[], approvalContextExtra: string[] }
  function createSemanticApprover(options) {
    const opts = options || {};
    const rules = opts.rules || {};
    const CHAT_RE = rules.chat || null;
    const ALLOW_RE = new RegExp('^(' + ALLOW_LABEL_PARTS.concat(rules.allowExtra || []).join('|') + ')$', 'i');
    const APPROVAL_CONTEXT_RE = new RegExp('(' + APPROVAL_CONTEXT_PARTS.concat(rules.approvalContextExtra || []).join('|') + ')', 'i');
    // A chat-scoped grant ("Allow for this chat") sits between "Always allow" and "Allow".
    const PREFER_ORDER = ['always', ...(CHAT_RE ? ['chat'] : []), 'allow', 'once'];

    function classifyLabel(label) {
      const l = cleanLabel(label);
      if (!l || l.length > 40) return '';
      if (DENY_RE.test(l)) return 'deny';
      if (ALWAYS_RE.test(l)) return 'always';
      if (CHAT_RE && CHAT_RE.test(l)) return 'chat';
      if (ONCE_RE.test(l)) return 'once';
      if (ALLOW_RE.test(l)) return 'allow';
      if (WEAK_RE.test(l)) return 'weak';
      return '';
    }

    function hasApprovalContext(text) {
      return APPROVAL_CONTEXT_RE.test(cleanText(text));
    }

    // buttons: [{ label, role }] for the clickable buttons inside one card.
    // Returns { target: index, role } or { hold: reason } or null when the card is not an approval.
    function chooseTarget(cardText, buttons, settings) {
      const s = sanitizeSettings(settings);
      const roles = buttons.map(b => b.role || classifyLabel(b.label));
      const positives = roles.map((r, i) => ({ r, i })).filter(x => x.r && x.r !== 'deny');
      if (!positives.length) return null;
      const hasDeny = roles.includes('deny');
      const strong = positives.some(x => x.r !== 'weak');
      const context = hasApprovalContext(cardText);
      // A card is an approval prompt when it pairs an allow-type button with a deny/cancel button,
      // or when it has an allow-type button and explicit approval wording.
      if (!(strong && (hasDeny || context)) && !(positives.length && hasDeny && context)) return null;
      if (!s.enabled) return { hold: 'disabled', pending: true };
      const payText = cardText + ' ' + buttons.map(b => cleanLabel(b.label)).join(' ');
      const hold = (typeof globalThis !== 'undefined' && globalThis.PaymentHold) || (typeof PaymentHold !== 'undefined' && PaymentHold) || null;
      if (hold && hold.isPaymentText(payText)) return { hold: 'payment: ' + hold.paymentMatch(payText), pending: true };
      if (s.mode === 'strict' && !context) return { hold: 'strict mode: no explicit approval wording', pending: true };
      const pick = (role) => { const x = positives.find(p => p.r === role); return x ? x.i : -1; };
      let idx = -1;
      if (s.preferAlways) {
        for (const role of PREFER_ORDER) { idx = pick(role); if (idx >= 0) break; }
      } else {
        idx = pick('once');
        if (idx < 0) idx = pick('allow');
        // preferAlways=false never grants a persistent "Always allow" or chat-scoped grant.
      }
      if (idx < 0 && hasDeny && context) idx = pick('weak');
      if (idx < 0) return { hold: 'no safe approve button', pending: true };
      return { target: idx, role: roles[idx] };
    }

    function sanitizeSettings(raw) {
      const out = { ...SETTINGS_DEFAULTS };
      if (!raw || typeof raw !== 'object') return out;
      if (typeof raw.enabled === 'boolean') out.enabled = raw.enabled;
      if (typeof raw.preferAlways === 'boolean') out.preferAlways = raw.preferAlways;
      if (['all', 'strict'].includes(raw.mode)) out.mode = raw.mode;
      const c = Number(raw.cooldownMs);
      if (Number.isFinite(c) && raw.cooldownMs !== null && raw.cooldownMs !== '') out.cooldownMs = Math.min(LIMITS.cooldownMax, Math.max(LIMITS.cooldownMin, Math.round(c)));
      return out;
    }

    const ALLOWED_ORIGINS = Array.isArray(opts.allowedOrigins) && opts.allowedOrigins.length ? opts.allowedOrigins : null;
    const ALLOWED_PATH_RE = opts.allowedPathPattern instanceof RegExp ? opts.allowedPathPattern : null;

    function isAllowedUrl(href) {
      if (!ALLOWED_ORIGINS && !ALLOWED_PATH_RE) return true;
      try {
        const u = new URL(href || (typeof location !== 'undefined' ? location.href : ''));
        if (ALLOWED_ORIGINS && !ALLOWED_ORIGINS.includes(u.origin)) return false;
        if (ALLOWED_PATH_RE && !ALLOWED_PATH_RE.test(u.pathname)) return false;
        return true;
      } catch (_) {
        return false;
      }
    }

    const api = {
      VERSION: opts.version || VERSION, SETTINGS_DEFAULTS, LIMITS,
      ALWAYS_RE, ONCE_RE, ALLOW_RE, WEAK_RE, DENY_RE, APPROVAL_CONTEXT_RE,
      cleanText, cleanLabel, classifyLabel, hasApprovalContext, chooseTarget, sanitizeSettings, cardKey, isAllowedUrl,
      name: opts.name, marker: opts.marker, storageKey: opts.storageKey, badgeColor: opts.badgeColor, windowPrefix: opts.windowPrefix, workers: opts.workers,
      composerSelectors: Array.isArray(opts.composerSelectors) && opts.composerSelectors.length ? opts.composerSelectors.slice() : null,
      allowedOrigins: ALLOWED_ORIGINS, allowedPathPattern: ALLOWED_PATH_RE, creditCheck: !!opts.creditCheck,
    };
    if (CHAT_RE) api.CHAT_RE = CHAT_RE;
    return api;
  }

  // Content-script runtime (isolated world). Finds approval prompts semantically:
  // a container (role=dialog / alertdialog / approval-card / compact message card) that pairs an
  // allow-type button with a deny/cancel button or explicit approval wording. Decides with
  // D.chooseTarget (strict denylist), then clicks once with cooldown + per-card dedup.
  function mountContentScript(D) {
    if (!D || typeof document === 'undefined' || typeof window === 'undefined') return;

    const VERSION = D.VERSION;
    const MARKER = D.marker;
    const GEN_KEY = D.windowPrefix + 'Gen';
    const CLEANUP_KEY = D.windowPrefix + 'Cleanup';
    const VERSION_KEY = D.windowPrefix + 'Version';
    const BUTTON_SELECTOR = 'button, [role="button"], input[type="button"], input[type="submit"]';
    const DIALOG_SELECTOR = '[role="dialog"], [role="alertdialog"], dialog';
    const APPROVAL_CARD_SELECTOR = '[class*="approval-card"], [data-approval-card], [data-testid*="approval"]';
    const MAX_UP = 12;
    const MAX_CARD_TEXT = 2500;
    const MAX_CLICKS_PER_CARD = 3;
    const RETRY_AFTER_MS = 6000;
    const SCAN_MS = 1500;
    const SYNC_KEYS = ['enabled', 'mode', 'preferAlways', 'cooldownMs'];

    const RT = (typeof ApprovalRuntime !== 'undefined' && ApprovalRuntime) || null;
    // One live instance per page, even if the extension is reloaded or injected twice.
    const generation = RT ? RT.createGeneration({ genKey: GEN_KEY, cleanupKey: CLEANUP_KEY, versionKey: VERSION_KEY, version: VERSION })
      : (() => {
        const GEN = (Number(window[GEN_KEY]) || 0) + 1;
        window[GEN_KEY] = GEN;
        if (typeof window[CLEANUP_KEY] === 'function') { try { window[CLEANUP_KEY](); } catch (_) {} }
        window[VERSION_KEY] = VERSION;
        return {
          gen: GEN,
          superseded: () => (Number(window[GEN_KEY]) || GEN) !== GEN,
          setCleanup: (fn) => { window[CLEANUP_KEY] = fn; },
        };
      })();

    let settings = { ...D.SETTINGS_DEFAULTS };
    let approvedCount = 0;
    let heldCount = 0;
    let lastAction = 'idle';
    let lastClickAt = 0;
    const urlAllowed = (href) => (typeof D.isAllowedUrl === 'function' ? D.isAllowedUrl(href) : true);
    const readPageIdentity = () => {
      const pick = (attrs) => {
        for (const a of attrs) {
          const el = document.querySelector('[' + a + ']');
          const v = el && el.getAttribute(a);
          if (v && String(v).trim()) return String(v).trim();
        }
        return '';
      };
      return { account: pick(['data-account-id', 'data-user-id']), workspace: pick(['data-workspace-id', 'data-org-id']) };
    };
    const checkCredit = D.creditCheck
      ? (info) => {
          const C = typeof DuetCredit !== 'undefined' ? DuetCredit : null;
          if (!C || typeof C.requestCreditCheck !== 'function') return Promise.resolve({ allow: false, reason: 'unknown' });
          return C.requestCreditCheck({ automatic: !(info && info.automatic === false), enabled: !(info && info.enabled === false), held: false, identity: readPageIdentity() });
        }
      : null;
    const nudge = (typeof NudgeMode !== 'undefined' && NudgeMode) ? NudgeMode.attachContentScript({ marker: MARKER, workers: D.workers, isAllowedUrl: urlAllowed, ...(checkCredit ? { checkCredit } : {}), ...(Array.isArray(D.composerSelectors) && D.composerSelectors.length ? { composerSelectors: D.composerSelectors } : {}) }) : null;
    const nodeState = new WeakMap();            // card element -> { key, clicks, at }
    const keyState = new Map();                 // card key -> { clicks, at } (survives re-render as a new node)
    const holds = new Map();                    // card key -> reason
    const store = (typeof chrome !== 'undefined' && chrome.storage) ? chrome.storage : null;

    const superseded = generation.superseded;

    const parentOf = RT ? RT.parentOf : (node) => {
      if (!node) return null;
      if (node.parentElement) return node.parentElement;
      const root = node.getRootNode && node.getRootNode();
      return root && root.host ? root.host : null;
    };
    const allRoots = RT ? RT.allRoots : (root = document) => {
      const roots = [root];
      for (const el of root.querySelectorAll('*')) if (el.shadowRoot) roots.push(...allRoots(el.shadowRoot));
      return roots;
    };
    const qsa = RT ? RT.qsa : ((sel) => allRoots().flatMap(r => [...r.querySelectorAll(sel)]));

    function labelOf(el) {
      const t = el.tagName === 'INPUT' ? el.value : (el.innerText || el.textContent || '');
      return D.cleanLabel(t || el.getAttribute('aria-label') || el.getAttribute('title') || '');
    }
    function cardText(el) {
      return D.cleanText(el.innerText || el.textContent || '');
    }
    const visible = RT ? RT.visible : (el) => {
      if (!el || !el.isConnected) return false;
      if (el.disabled || el.getAttribute('aria-disabled') === 'true' || el.getAttribute('aria-hidden') === 'true') return false;
      const r = el.getBoundingClientRect();
      if (!r.width || !r.height) return false;
      const s = getComputedStyle(el);
      return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
    };
    const isBadge = (el) => !!(el && el.closest && el.closest('#' + MARKER + '-badge'));

    function buttonsIn(card) {
      return [...card.querySelectorAll(BUTTON_SELECTOR)].filter(b => visible(b) && !isBadge(b));
    }

    // Walk up from an allow-type button to the approval container.
    function cardFor(btn) {
      for (let n = parentOf(btn), i = 0; n && i < MAX_UP; n = parentOf(n), i++) {
        if (n === document.body || n === document.documentElement) break;
        if (n.matches && (n.matches(DIALOG_SELECTOR) || n.matches(APPROVAL_CARD_SELECTOR))) return n;
        const btns = buttonsIn(n);
        if (btns.length > 8) break; // reached a toolbar / page region, not a card
        const roles = btns.map(labelOf).map(D.classifyLabel);
        if (roles.includes('deny')) return n;
        const text = cardText(n);
        if (text.length > MAX_CARD_TEXT) break;
        if (D.hasApprovalContext(text) && roles.filter(r => r && r !== 'deny').length >= 1 && btns.length >= 1 && text.length > labelOf(btn).length + 8) {
          // keep climbing while the parent is still a compact card that holds the same buttons
          const p = parentOf(n);
          if (p && p !== document.body && buttonsIn(p).length === btns.length && cardText(p).length <= MAX_CARD_TEXT && !p.matches(DIALOG_SELECTOR)) continue;
          return n;
        }
      }
      return null;
    }

    function findCards() {
      const cards = new Map();
      for (const b of qsa(BUTTON_SELECTOR)) {
        if (isBadge(b) || !visible(b)) continue;
        const role = D.classifyLabel(labelOf(b));
        if (!role || role === 'deny') continue;
        let card = cardFor(b);
        if (card) card = widen(card);
        if (card && !cards.has(card)) cards.set(card, true);
      }
      return [...cards.keys()];
    }

    // Include the text of a labelled heading / nearby prompt so denylist sees the full context.
    // Text of the card minus its button labels: empty when the container is only a button row.
    function bodyText(card) {
      let text = cardText(card);
      for (const b of card.querySelectorAll(BUTTON_SELECTOR)) { const l = D.cleanText(b.innerText || b.textContent || ''); if (l) text = text.replace(l, ' '); }
      return D.cleanText(text);
    }
    // If the detected container is only the button row (e.g. the row holds Deny + Allow but the prompt
    // text sits in a sibling), widen to the nearest ancestor that also contains the prompt text, so the
    // denylist always sees the full prompt. Never widens past a dialog or into a large page region.
    function widen(card) {
      if (bodyText(card).length >= 4) return card;
      let best = card;
      for (let n = parentOf(card), i = 0; n && i < 4; n = parentOf(n), i++) {
        if (n === document.body || n === document.documentElement) break;
        if (buttonsIn(n).length > 8 || cardText(n).length > MAX_CARD_TEXT) break;
        best = n;
        if (bodyText(n).length >= 4 || (n.matches && n.matches(DIALOG_SELECTOR))) break;
      }
      return best;
    }
    function contextText(card) {
      let text = cardText(card);
      const ids = ((card.getAttribute('aria-labelledby') || '') + ' ' + (card.getAttribute('aria-describedby') || '')).trim();
      if (ids) for (const id of ids.split(/\s+/)) { const el = document.getElementById(id); if (el && !card.contains(el)) text += ' ' + cardText(el); }
      return text;
    }

    function mark(card, state, reason) {
      if (card.getAttribute('data-' + MARKER) !== state) card.setAttribute('data-' + MARKER, state);
      if (reason) { if (card.getAttribute('data-' + MARKER + '-reason') !== reason) card.setAttribute('data-' + MARKER + '-reason', reason); }
      else if (card.hasAttribute('data-' + MARKER + '-reason')) card.removeAttribute('data-' + MARKER + '-reason');
    }

    function scan() {
      if (superseded()) { cleanup(); return; }
      const href = (typeof window !== 'undefined' && window.location && typeof window.location.href === 'string') ? window.location.href : '';
      if (!urlAllowed(href)) {
        badgeApi.destroy();
        const b = document.getElementById(MARKER + '-badge');
        if (b && b.remove) b.remove();
        return;
      }
      const now = Date.now();
      const cards = findCards();
      const liveKeys = new Set();
      let pending = 0;
      for (const card of cards) {
        const btns = buttonsIn(card);
        const buttons = btns.map(b => ({ label: labelOf(b) }));
        const text = contextText(card);
        const decision = D.chooseTarget(text, buttons, settings);
        if (!decision) continue;
        pending++;
        const key = D.cardKey(text);
        liveKeys.add(key);
        if (decision.hold) {
          holds.set(key, decision.hold);
          mark(card, 'held', decision.hold);
          if (decision.hold !== 'disabled') lastAction = 'held: ' + decision.hold;
          continue;
        }
        holds.delete(key);
        if (!settings.enabled) continue;
        const ns = nodeState.get(card) || { key, clicks: 0, at: 0 };
        const ks = keyState.get(key) || { clicks: 0, at: 0 };
        const clicks = Math.max(ns.key === key ? ns.clicks : 0, ks.clicks);
        const lastAt = Math.max(ns.key === key ? ns.at : 0, ks.at);
        if (clicks >= MAX_CLICKS_PER_CARD) { mark(card, 'gave-up', 'card stayed after ' + clicks + ' clicks'); continue; }
        if (now - lastAt < RETRY_AFTER_MS) continue;                 // per-card dedup / retry window
        if (now - lastClickAt < settings.cooldownMs) continue;        // global cooldown
        const target = btns[decision.target];
        if (!target || !visible(target)) continue;
        // Re-read right before clicking: the card may have changed.
        const again = D.chooseTarget(contextText(card), buttonsIn(card).map(b => ({ label: labelOf(b) })), settings);
        if (!again || again.hold || labelOf(buttonsIn(card)[again.target] || target) !== labelOf(target)) continue;
        const st = { clicks: clicks + 1, at: now };
        nodeState.set(card, { key, ...st });
        keyState.set(key, st);
        lastClickAt = now;
        mark(card, 'approved');
        try { target.click(); } catch (_) {}
        approvedCount++;
        lastAction = 'clicked ' + labelOf(target) + ' ' + new Date().toLocaleTimeString();
        if (store) { try { store.local.set({ [D.storageKey]: approvedCount }); } catch (_) {} }
      }
      for (const k of [...holds.keys()]) if (!liveKeys.has(k)) holds.delete(k);
      heldCount = holds.size;
      if (keyState.size > 500) for (const [k, v] of keyState) if (now - v.at > 10 * 60 * 1000) keyState.delete(k);
      renderBadge(pending);
    }

    // ---------- badge ----------
    let badgeApi = null;
    if (RT) {
      badgeApi = RT.createBadge({
        id: MARKER + '-badge',
        marker: MARKER,
        title: D.name + ' Auto-Approve v' + VERSION + ': click to toggle',
        prefix: D.name + ' auto-approve: ',
        version: VERSION,
        color: D.badgeColor,
        onToggle: () => {
          if (superseded()) return;
          settings.enabled = !settings.enabled;
          if (store) { try { store.sync.set({ enabled: settings.enabled }); } catch (_) {} }
          lastAction = settings.enabled ? 'enabled' : 'disabled';
          scan();
        },
      });
    } else {
      let badge = null;
      let clickBound = false;
      function onBadgeClick(e) {
        e.preventDefault(); e.stopPropagation();
        if (superseded()) return;
        settings.enabled = !settings.enabled;
        if (store) { try { store.sync.set({ enabled: settings.enabled }); } catch (_) {} }
        lastAction = settings.enabled ? 'enabled' : 'disabled';
        scan();
      }
      badgeApi = {
        render: (pending) => {
          if (!document.documentElement || window !== window.top) return;
          if (!badge || !badge.isConnected) {
            badge = document.getElementById(MARKER + '-badge');
            if (!badge) {
              badge = document.createElement('div');
              badge.id = MARKER + '-badge';
              document.documentElement.appendChild(badge);
            }
            badge.setAttribute('data-' + MARKER, 'badge');
            badge.setAttribute('role', 'button');
            badge.style.cssText = 'position:fixed;right:12px;bottom:90px;z-index:2147483647;font:12px/1.4 -apple-system,system-ui,sans-serif;padding:4px 9px;border-radius:999px;cursor:pointer;user-select:none;box-shadow:0 1px 4px rgba(0,0,0,.25);opacity:.85';
            badge.title = D.name + ' Auto-Approve v' + VERSION + ': click to toggle';
            clickBound = false;
          }
          if (!clickBound) { badge.addEventListener('click', onBadgeClick); clickBound = true; }
          const text = D.name + ' auto-approve: ' + (settings.enabled ? 'ON' : 'OFF') + ' · ' + approvedCount + (heldCount ? ' · held ' + heldCount : '');
          if (badge.textContent !== text) badge.textContent = text;
          const bg = settings.enabled ? D.badgeColor : 'rgb(95, 99, 104)';
          if (badge.style.backgroundColor !== bg) badge.style.backgroundColor = bg;
          if (badge.style.color !== 'rgb(255, 255, 255)') badge.style.color = 'rgb(255, 255, 255)';
          const state = { enabled: settings.enabled, count: approvedCount, held: heldCount, pending, lastAction, version: VERSION };
          if (badge.dataset.pending !== String(state.pending)) badge.dataset.pending = String(state.pending);
          if (badge.dataset.last !== lastAction) badge.dataset.last = lastAction;
          if (badge.dataset.version !== VERSION) badge.dataset.version = VERSION;
        },
        destroy: () => { const b = document.getElementById(MARKER + '-badge'); if (b) { try { b.removeEventListener('click', onBadgeClick); } catch (_) {} } clickBound = false; },
        element: () => document.getElementById(MARKER + '-badge'),
      };
    }
    function renderBadge(pending) {
      if (RT) {
        badgeApi.render({ enabled: settings.enabled, count: approvedCount, held: heldCount, pending, lastAction, version: VERSION });
      } else {
        badgeApi.render(pending);
      }
    }

    // ---------- scheduling ----------
    let scheduler = null;
    if (RT) {
      scheduler = RT.createScheduler({
        scheduleMs: 250,
        intervalMs: SCAN_MS,
        onScan: () => scan(),
        shadowRoots: false,
        badgeId: MARKER + '-badge',
        nudgeId: MARKER + '-nudge',
        isBadgeElement: () => false,
        isIgnoredNode: (n) => {
          if (!n) return false;
          const el = n.nodeType === 1 ? n : n.parentElement;
          const b = document.getElementById(MARKER + '-badge');
          if (b && el && (el === b || b.contains(el))) return true;
          const t = document.getElementById(MARKER + '-nudge');
          return Boolean(t && el && (el === t || t.contains(el)));
        },
      });
    } else {
      let timer = null;
      let intervalId = null;
      let observer = null;
      function schedule() { if (timer) return; timer = setTimeout(() => { timer = null; scan(); }, 250); }
      function isBadgeNode(n) {
        if (!n) return false;
        const el = n.nodeType === 1 ? n : n.parentElement;
        const b = document.getElementById(MARKER + '-badge');
        if (b && el && (el === b || b.contains(el))) return true;
        const t = document.getElementById(MARKER + '-nudge');
        return Boolean(t && el && (el === t || t.contains(el)));
      }
      function onMutations(records) {
        for (const rec of records) {
          if (isBadgeNode(rec.target)) continue;
          if (rec.type === 'childList') {
            const changed = [...rec.addedNodes, ...rec.removedNodes];
            if (changed.length && changed.every(n => n.nodeType === 1 && (n.id === MARKER + '-badge' || n.id === MARKER + '-nudge'))) continue;
          }
          schedule();
          return;
        }
      }
      scheduler = {
        start() { observer = new MutationObserver(onMutations); observer.observe(document.documentElement, { childList: true, subtree: true, characterData: true }); intervalId = setInterval(scan, SCAN_MS); },
        stop() { try { observer && observer.disconnect(); } catch (_) {} if (intervalId) { clearInterval(intervalId); intervalId = null; } if (timer) { clearTimeout(timer); timer = null; } },
        schedule,
        observeRoots() {},
      };
    }
    function cleanup() {
      scheduler.stop();
      badgeApi.destroy();
      if (nudge) { try { nudge.stop(); } catch (_) {} }
    }
    if (RT) generation.setCleanup(cleanup);
    else {
      window[CLEANUP_KEY] = cleanup;
      window[VERSION_KEY] = VERSION;
    }

    function start() {
      scheduler.start();
      if (!store) { scan(); return; }
      Promise.all([
        store.sync.get(SYNC_KEYS),
        store.local.get({ [D.storageKey]: 0 }),
      ]).then(([sync, local]) => {
        settings = D.sanitizeSettings(sync || {});
        approvedCount = Math.max(approvedCount, Number(local[D.storageKey]) || 0);
        scan();
      }).catch(() => scan());
      store.onChanged.addListener((ch, area) => {
        if (area === 'sync') {
          const next = { ...settings };
          for (const k of SYNC_KEYS) if (ch[k]) next[k] = ch[k].newValue;
          settings = D.sanitizeSettings(next);
        }
        scheduler.schedule();
      });
    }
    start();
  }

  // Popup wiring shared by the per-extension popup.js files.
  function initPopup(D) {
    if (!D || typeof document === 'undefined') return;
    const $ = id => document.getElementById(id);
    $('ver').textContent = 'v' + D.VERSION;
    function render(s) {
      $('enabled').checked = !!s.enabled;
      $('preferAlways').checked = !!s.preferAlways;
      $('cooldownMs').value = String(s.cooldownMs);
      for (const r of document.querySelectorAll('input[name="mode"]')) r.checked = r.value === s.mode;
    }
    const load = () => chrome.storage.sync.get(null, raw => render(D.sanitizeSettings({ ...D.SETTINGS_DEFAULTS, ...raw })));
    load();
    chrome.storage.local.get({ [D.storageKey]: 0 }, l => { $('status').textContent = 'Approvals so far: ' + (Number(l[D.storageKey]) || 0); });
    for (const k of ['enabled', 'preferAlways']) $(k).addEventListener('change', () => chrome.storage.sync.set({ [k]: $(k).checked }));
    $('cooldownMs').addEventListener('change', () => {
      const s = D.sanitizeSettings({ cooldownMs: Number($('cooldownMs').value) });
      $('cooldownMs').value = String(s.cooldownMs);
      chrome.storage.sync.set({ cooldownMs: s.cooldownMs });
    });
    for (const r of document.querySelectorAll('input[name="mode"]')) r.addEventListener('change', () => { if (r.checked) chrome.storage.sync.set({ mode: r.value }); });
    chrome.storage.onChanged.addListener((ch, area) => {
      if (area === 'sync') load();
      if (area === 'local' && ch[D.storageKey]) $('status').textContent = 'Approvals so far: ' + (Number(ch[D.storageKey].newValue) || 0);
    });
    if (typeof NudgeMode !== 'undefined' && NudgeMode) NudgeMode.attachPopup();
  }

  return { VERSION, SETTINGS_DEFAULTS, LIMITS, createSemanticApprover, mountContentScript, initPopup };
})();

if (typeof globalThis !== 'undefined') globalThis.SemanticApprover = SemanticApprover;
if (typeof module !== 'undefined' && module.exports) {
  if (typeof globalThis.PaymentHold === 'undefined') {
    try { globalThis.PaymentHold = require('./payment-hold.js'); } catch (_) {
      try { globalThis.PaymentHold = require('../shared/payment-hold.js'); } catch (_) {}
    }
  }
  module.exports = SemanticApprover;
}

// Per-extension configuration (extensions/duet-auto-approve/approver.config.js).
const APPROVER_CONFIG = {
  version: "1.2.0",
  name: "Duet",
  marker: "duet-auto-approve",
  storageKey: "duaApprovals",
  badgeColor: "rgb(193, 95, 60)",
  windowPrefix: "__duetAutoApprove",
  rules: {
    chat: new RegExp("^(allow for this (chat|conversation|session|task)|allow (in|during) this (chat|conversation|session|task)|allow for (the )?(chat|conversation|session))$", "i"),
    allowExtra: [
      "allow tool",
      "allow claude"
    ],
    approvalContextExtra: [
      "\\bmcp\\b",
      "computer use",
      "use (this |the )?(tool|connector|integration)",
      "permission to"
    ]
  },
  allowedOrigins: [
    "https://claude.ai"
  ],
  allowedPathPattern: new RegExp("^\\/duet\\/?$", "i"),
  composerSelectors: [
    "textarea[aria-label=\"Message Claude Duet\"]"
  ],
  creditCheck: true
};
const DAA = SemanticApprover.createSemanticApprover(APPROVER_CONFIG);
if (typeof module !== 'undefined' && module.exports) module.exports = DAA;
