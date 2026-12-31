'use strict';

// Muse Auto-Approve 2.0.0 content script (isolated world).
// Finds Muse approval cards with the same DOM markers the installed 1.6.0 extension uses,
// decides with MAA.decide (mode / includeActions / trust lists / purchase + denylist holds),
// and clicks Always allow (preferAlways) or Allow once, with per-card dedup and settle windows.
(() => {
  const M = typeof MAA !== 'undefined' ? MAA : null;
  if (!M) return;
  const VERSION = M.VERSION;
  const MARKER = 'muse-auto-approve';
  function isAllowedNudgeUrl(href) {
    try {
      const u = new URL(href || (typeof location !== 'undefined' ? location.href : ''));
      return u.origin === 'https://muse.ai' && /^\/(?:$|chat(?:\/|$))/i.test(u.pathname);
    } catch (_) {
      return false;
    }
  }
  const nudge = (typeof NudgeMode !== 'undefined' && NudgeMode) ? NudgeMode.attachContentScript({ marker: MARKER, isAllowedUrl: isAllowedNudgeUrl }) : null;

  const MAX_DEPTH = 6;
  const MAX_CONTEXT_TEXT = 1500;
  const RETRY_AFTER_MS = 5000;
  const SETTLE_MS = 1000;
  const MENU_WAIT_MS = 1000;
  const REVIEW_RETRY_MS = 10000;
  const REVIEW_BLOCK_MS = 10 * 60 * 1000;
  const BUTTON_SELECTOR = 'button, [role="button"]';
  const PRIMARY_SELECTOR = '[data-hatch-approval-primary-action="true"]';
  const SUB_APPROVAL_SELECTOR = '[role="button"][aria-expanded]';
  const MENU_SELECTOR = '[aria-haspopup="menu"]';
  const PREVIEW_SELECTOR = 'button[aria-expanded="false"]';
  const BACKGROUND_SURFACE_SELECTOR = '[data-testid="hatch-inline-approval-card"][data-hatch-background-approval-surface="true"]';
  const CARD_SELECTOR = '[data-testid="hatch-inline-approval-card"]:not([data-hatch-background-approval-surface="true"])';
  const AVATAR_SELECTOR = '[data-hatch-avatar-interaction="true"]';
  const ID_ATTR = 'data-maa-approval-id';
  const MARK_EVENT = 'maa-mark';
  const MARK_REQUEST_ATTR = 'data-maa-mark-request';
  const MARKED_ATTR = 'data-maa-marked';
  const POLICY_ATTR = 'data-maa-policy';
  const PENDING_ATTR = 'data-maa-pending';
  const SITE_ATTR = 'data-maa-site';
  const OPTION_KIND_ATTR = 'data-maa-option-kind';
  const LABEL_KIND_ATTR = 'data-maa-label-kind';
  const SCOPE_ATTR = 'data-maa-scope';
  const STATE_ATTR = 'data-maa-state';

  // ---------- pure-ish helpers usable from tests ----------
  function labelOf(el) {
    return M.cleanText(el.innerText || el.textContent || el.getAttribute('aria-label') || '');
  }

  const RT = (typeof ApprovalRuntime !== 'undefined' && ApprovalRuntime) || null;
  // Parent that also crosses open shadow-root boundaries.
  const parentOf = RT ? RT.parentOf : (node) => {
    if (!node) return null;
    if (node.parentElement) return node.parentElement;
    const root = node.getRootNode && node.getRootNode();
    return root && root.host ? root.host : null;
  };

  function closestAcrossShadow(node, selector) {
    for (let n = node; n; n = parentOf(n)) if (n.matches && n.matches(selector)) return n;
    return null;
  }

  // All open roots: document plus nested open shadow roots (hardening for web-component UIs).
  const allRoots = RT ? RT.allRoots : (root = document) => {
    const roots = [root];
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) roots.push(...allRoots(el.shadowRoot));
    }
    return roots;
  };
  const qsa = RT ? RT.qsa : ((sel) => allRoots().flatMap(r => [...r.querySelectorAll(sel)]));

  const api = { VERSION, labelOf, parentOf, closestAcrossShadow, allRoots, qsa,
    selectors: { BUTTON_SELECTOR, PRIMARY_SELECTOR, SUB_APPROVAL_SELECTOR, MENU_SELECTOR, PREVIEW_SELECTOR, BACKGROUND_SURFACE_SELECTOR, CARD_SELECTOR, AVATAR_SELECTOR } };
  if (typeof module !== 'undefined' && module.exports && typeof window === 'undefined') { module.exports = api; return; }
  if (typeof document === 'undefined' || typeof window === 'undefined') return;

  // One live instance per page, even if the extension is reloaded or injected twice.
  const generation = RT ? RT.createGeneration({ genKey: '__museAutoApproveGen', cleanupKey: '__museAutoApproveCleanup', versionKey: '__museAutoApproveVersion', version: VERSION })
    : { gen: (Number(window.__museAutoApproveGen) || 0) + 1, superseded: () => (Number(window.__museAutoApproveGen) || 0) !== (Number(window.__museAutoApproveGen) || 0), setCleanup: (fn) => { window.__museAutoApproveCleanup = fn; } };
  if (!RT) {
    const GEN0 = (Number(window.__museAutoApproveGen) || 0) + 1;
    window.__museAutoApproveGen = GEN0;
    if (typeof window.__museAutoApproveCleanup === 'function') { try { window.__museAutoApproveCleanup(); } catch (_) {} }
  }

  let settings = { ...M.SETTINGS_DEFAULTS };
  let allowOnce = [];
  const usedOnce = new Set();
  const handledAt = new WeakMap();
  const handledKeys = new Map();
  const handledIds = new Map();
  const settleUntil = new WeakMap();
  const inflight = new WeakSet();
  const seenIds = new Set();
  const holds = new Map(); // key -> reason (for badge)
  let approvedCount = 0;
  let lastAction = 'idle';
  let lastReviewAt = 0;
  let lastClickedBanner = '';
  let blockedBanner = { text: '', at: 0 };

  const alive = () => (RT ? !generation.superseded() && !!chrome.runtime?.id : (Number(window.__museAutoApproveGen) || generation.gen) === generation.gen && !!chrome.runtime?.id);
  const hasChrome = typeof chrome !== 'undefined' && chrome.storage;

  function isClickable(el) {
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') return false;
    if (el.getClientRects().length === 0) return false;
    const s = getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none';
  }

  function cardState(scope) {
    const card = closestAcrossShadow(scope, CARD_SELECTOR);
    const state = (card && scope.getAttribute(ID_ATTR) && scope.getAttribute(STATE_ATTR)) || '';
    return state;
  }

  function findAllowButtons(scope) {
    const candidates = [...scope.querySelectorAll(BUTTON_SELECTOR)].filter(isClickable).map(b => ({
      el: b,
      text: labelOf(b),
      primary: b.matches(PRIMARY_SELECTOR),
      menu: b.matches(MENU_SELECTOR),
      kind: b.getAttribute(OPTION_KIND_ATTR) || '',
      labelKind: b.getAttribute(LABEL_KIND_ATTR) || '',
      scope: b.getAttribute(SCOPE_ATTR) || '',
    }));
    // A menu trigger that is itself labelled "Always allow" is not a menu; keep menu flag only for real triggers.
    for (const c of candidates) if (c.menu && (M.ALWAYS_RE.test(c.text) || M.ONCE_RE.test(c.text))) c.menu = false;
    return M.pickAllowButtons(candidates, cardState(scope));
  }

  function approvalBody(node) {
    for (let i = 0, n = node; n && i < MAX_DEPTH; i++, n = parentOf(n)) {
      let text = labelOf(n);
      for (const b of n.querySelectorAll(BUTTON_SELECTOR)) text = text.replace(labelOf(b), '');
      text = text.trim();
      if (!text) continue;
      return text.length <= MAX_CONTEXT_TEXT && M.CONTEXT_RE.test(text) ? n : null;
    }
    return null;
  }

  function hasDeny(scope) {
    return [...scope.querySelectorAll(BUTTON_SELECTOR)].some(b => M.DENY_RE.test(labelOf(b)) && isClickable(b));
  }

  function subHeading(item) {
    const head = item.querySelector('span[title]');
    return head ? [...head.childNodes].map(n => n.textContent).join(' ') : '';
  }

  function approvalCards() {
    const cards = new Map();
    for (const card of qsa(CARD_SELECTOR)) {
      const items = [...card.querySelectorAll(SUB_APPROVAL_SELECTOR)].filter(item => item.querySelector(PRIMARY_SELECTOR));
      const scopes = items.length ? items.map(item => [item, subHeading(item)]) : [[card, '']];
      for (const [node, heading] of scopes) {
        const found = (node.hasAttribute(ID_ATTR) || hasDeny(node) || node.querySelector(PRIMARY_SELECTOR)) && findAllowButtons(node);
        if (!found) continue;
        cards.set(node, { ...found, menu: node.querySelector(MENU_SELECTOR), body: card, heading, surface: card.getAttribute('data-hatch-approval-surface') || '', approvalId: node.getAttribute(ID_ATTR) || '', muse: true });
      }
    }
    // Unmarked cards: walk up from a deny button to the nearest container holding an allow button.
    for (const deny of qsa(BUTTON_SELECTOR)) {
      if (closestAcrossShadow(deny, CARD_SELECTOR) || closestAcrossShadow(deny, BACKGROUND_SURFACE_SELECTOR)) continue;
      if (!M.DENY_RE.test(labelOf(deny)) || !isClickable(deny)) continue;
      let node = parentOf(deny);
      for (let i = 0; node && i < MAX_DEPTH; i++, node = parentOf(node)) {
        const buttons = findAllowButtons(node);
        if (!buttons) continue;
        const body = !cards.has(node) && approvalBody(node);
        if (body) cards.set(node, { ...buttons, body, heading: '', surface: '', approvalId: '', muse: false });
        break;
      }
    }
    return cards;
  }

  function freshPurchase(node) {
    const token = Math.random().toString(36).slice(2);
    node.setAttribute(MARK_REQUEST_ATTR, token);
    node.dispatchEvent(new CustomEvent(MARK_EVENT));
    if (node.getAttribute(MARKED_ATTR) === token) return node.hasAttribute('data-maa-purchase');
    return node.hasAttribute('data-maa-purchase') ? true : null;
  }

  function cardOf(node, buttons) {
    const attr = name => node.getAttribute(name) || buttons.body.getAttribute(name) || '';
    const p1 = freshPurchase(node);
    const p2 = buttons.body !== node ? freshPurchase(buttons.body) : false;
    const purchase = p1 === true || p2 === true ? true : (p1 === null && p2 !== true ? null : false);
    const parsed = M.parseCard(labelOf(buttons.body), buttons.heading, attr(POLICY_ATTR), attr(SITE_ATTR));
    const attrs = {};
    const purchaseEl = [node, buttons.body, ...buttons.body.querySelectorAll('[data-maa-purchase]')].find(el => el.hasAttribute && el.hasAttribute('data-maa-purchase'));
    if (purchaseEl) attrs['data-maa-purchase'] = purchaseEl.getAttribute('data-maa-purchase');
    return { ...parsed, purchase, text: labelOf(buttons.body), attrs, approvalId: attr(ID_ATTR) };
  }

  function onceAllowed(key) { return allowOnce.includes(key) && !usedOnce.has(key); }

  function handledElsewhere({ approvalId, surface }, key, now) {
    if (approvalId) return now - (handledIds.get(approvalId) || 0) < RETRY_AFTER_MS;
    const last = handledKeys.get(key);
    return !!last && last.surface !== surface && now - last.at < RETRY_AFTER_MS;
  }

  async function openAlwaysItem(menu) {
    if (menu.getAttribute('aria-expanded') !== 'true') {
      menu.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, cancelable: true, button: 0, pointerType: 'mouse' }));
      menu.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true, button: 0 }));
    }
    for (let waited = 0; waited < MENU_WAIT_MS; waited += 100) {
      await new Promise(r => setTimeout(r, 100));
      const id = menu.getAttribute('aria-controls');
      const list = (id && (menu.getRootNode().getElementById ? menu.getRootNode().getElementById(id) : document.getElementById(id))) || qsa('[role="menu"]').find(m => m.getClientRects().length);
      if (!list) continue;
      const item = [...list.querySelectorAll('[role="menuitem"], [role="menuitemradio"], button')].find(i => M.ALWAYS_RE.test(labelOf(i)));
      if (item) return item;
    }
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    return null;
  }

  async function clickAllow(node, buttons, preferAlways, allowed) {
    const { always, once, menu, data } = buttons;
    if (!allowed()) return null;
    const item = preferAlways && !always && once && menu && !data && isClickable(menu) ? await openAlwaysItem(menu) : null;
    const target = item || M.clickTarget(buttons, preferAlways);
    if (!target) return null;
    const inPlace = item ? true : target.isConnected && (node.contains(target) || closestAcrossShadow(target, '*') && node.contains(target));
    if (!inPlace || !allowed(target)) {
      if (item) document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
      return null;
    }
    target.click();
    return (item || target === always) ? 'always' : 'once';
  }

  function stillAllowed(node, buttons, key, onceOnly, target) {
    if (!node.isConnected) return false;
    const card = cardOf(node, buttons);
    if (M.cardKey(card) !== key) return false;
    if (!M.decide(settings, card, onceOnly).ok) return false;
    if (!target || !buttons.data) return true;
    const again = findAllowButtons(node);
    return M.samePick(buttons, again, target) || target.getAttribute('role') === 'menuitem';
  }

  async function approve(node, buttons, card, key, onceOnly) {
    if (inflight.has(node)) return;
    inflight.add(node);
    if (onceOnly) usedOnce.add(key);
    const now = Date.now();
    handledAt.set(node, now);
    handledKeys.set(key, { at: now, surface: buttons.surface, node });
    if (buttons.approvalId) handledIds.set(buttons.approvalId, now);
    settleUntil.set(buttons.body, now + SETTLE_MS);
    try {
      const kind = await clickAllow(node, buttons, settings.preferAlways && !onceOnly, target => stillAllowed(node, buttons, key, onceOnly, target));
      if (!kind) {
        handledAt.delete(node);
        if (onceOnly) usedOnce.delete(key);
        return;
      }
      holds.delete(key);
      approvedCount++;
      lastAction = 'clicked ' + kind + ' ' + new Date().toLocaleTimeString();
      if (onceOnly && hasChrome) {
        chrome.storage.local.get({ allowOnce: [] }, d => chrome.storage.local.set({ allowOnce: (d.allowOnce || []).filter(k => k !== key) }));
      }
      if (hasChrome) chrome.storage.local.set({ maaApprovals: approvedCount });
      console.info('[MuseAutoApprove] approved', kind, card.host || card.action);
    } finally {
      inflight.delete(node);
    }
  }

  // ---------- background approvals (other chats / scheduled tasks) ----------
  function panelPreviews() {
    const panel = qsa(CARD_SELECTOR + '[data-hatch-approval-surface="panel"]')[0];
    const section = panel && closestAcrossShadow(panel, 'section');
    if (!section) return [];
    return [...section.querySelectorAll(PREVIEW_SELECTOR)].filter(b => !closestAcrossShadow(b, CARD_SELECTOR) && isClickable(b));
  }

  function reviewPreviews(previews, now, canExpand) {
    let trusted = 0;
    for (const preview of previews) {
      const purchase = freshPurchase(preview);
      const policy = preview.getAttribute(POLICY_ATTR) || '';
      const card = { ...M.parseCard(labelOf(preview), '', policy, preview.getAttribute(SITE_ATTR) || ''), purchase, text: labelOf(preview), attrs: {} };
      const key = M.cardKey(card);
      if (!M.decide(settings, card, onceAllowed(key)).ok) continue;
      if (canExpand && !trusted && settings.openBackground && now - (handledAt.get(preview) || 0) >= RETRY_AFTER_MS) {
        handledAt.set(preview, now);
        preview.click();
      }
      trusted++;
    }
    return trusted;
  }

  function hiddenPending() {
    const all = document.documentElement.getAttribute(PENDING_ATTR);
    return all === null ? null : all.split(' ').filter(id => id && !seenIds.has(id));
  }

  function backgroundEntry(hidden) {
    const review = qsa(BACKGROUND_SURFACE_SELECTOR + ' button')[0];
    if (review && isClickable(review)) return review;
    if (!hidden?.length) return null;
    const tab = qsa('button[aria-pressed]').find(b => M.APPROVALS_TAB_RE.test(b.getAttribute('aria-label') || ''));
    if (tab) return tab.getAttribute('aria-pressed') === 'true' ? null : tab;
    const avatar = qsa(AVATAR_SELECTOR)[0];
    return avatar && isClickable(avatar) ? avatar : null;
  }

  function bannerText() {
    const el = qsa(BACKGROUND_SURFACE_SELECTOR)[0];
    return el ? labelOf(el) : '';
  }

  function openBackgroundApproval(now, signature, hidden) {
    if (!signature || (signature === blockedBanner.text && now - blockedBanner.at < REVIEW_BLOCK_MS)) return;
    const target = backgroundEntry(hidden);
    if (!target) return;
    const followUp = target.matches('button[aria-pressed]') && signature === lastClickedBanner;
    if (now - lastReviewAt < REVIEW_RETRY_MS && !followUp) return;
    lastReviewAt = now;
    lastClickedBanner = signature;
    target.click();
  }

  // ---------- scan ----------
  function scan() {
    if (!alive()) { cleanup(); return; }
    observeShadowRoots();
    const now = Date.now();
    let trusted = 0, pending = 0;
    const cards = settings.enabled ? [...approvalCards()] : [];
    const busy = new Set();
    const activeHeld = new Set();
    for (const [node, buttons] of cards) {
      const card = cardOf(node, buttons);
      const key = M.cardKey(card);
      if (card.approvalId) seenIds.add(card.approvalId);
      if (handledElsewhere(buttons, key, now)) { trusted++; busy.add(buttons.body); continue; }
      const onceOnly = onceAllowed(key);
      const d = M.decide(settings, card, onceOnly);
      const target = M.clickTarget(buttons, settings.preferAlways && !onceOnly);
      if (!d.ok || !target) {
        pending++;
        if (!d.ok) {
          holds.set(key, d.reason);
          activeHeld.add(key);
          if (d.reason !== 'disabled' && d.reason !== 'not trusted' && node.getAttribute('data-' + MARKER) !== 'held') {
            node.setAttribute('data-' + MARKER, 'held');
            node.setAttribute('data-' + MARKER + '-reason', d.reason);
          }
        }
        continue;
      }
      holds.delete(key);
      trusted++;
      // One click per combined card per round; wait for Muse to redraw before the next item.
      if (busy.has(buttons.body) || now < (settleUntil.get(buttons.body) || 0)) { busy.add(buttons.body); continue; }
      busy.add(buttons.body);
      const last = handledAt.get(node) || 0;
      const prev = handledKeys.get(key);
      // Same key clicked on this very node recently: wait. Node replaced by a re-render with same key: also wait retry window.
      if (now - last < RETRY_AFTER_MS) continue;
      if (prev && prev.node !== node && prev.surface === buttons.surface && now - prev.at < RETRY_AFTER_MS) continue;
      approve(node, buttons, card, key, onceOnly);
    }
    for (const k of [...holds.keys()]) if (!activeHeld.has(k)) holds.delete(k);
    const previews = settings.enabled ? panelPreviews() : [];
    for (const p of previews) { const id = p.getAttribute(ID_ATTR); if (id) seenIds.add(id); }
    trusted += reviewPreviews(previews, now, !trusted);
    renderBadge(pending);
    if (!settings.enabled || !settings.openBackground || trusted) return;
    const hidden = hiddenPending();
    const banner = bannerText();
    const signature = hidden?.length ? hidden.join(' ') : banner;
    const panelOpen = previews.length || cards.some(([, b]) => b.surface === 'panel');
    if (!panelOpen) openBackgroundApproval(now, signature, hidden);
    else blockedBanner = { text: lastClickedBanner || signature, at: now };
  }

  // ---------- badge (no flashing: DOM is only touched when something changed) ----------
  const badgeApi = RT ? RT.createBadge({
    id: MARKER + '-badge', marker: MARKER, title: 'Muse Auto-Approve v' + VERSION + ': click to toggle',
    prefix: 'Muse auto-approve: ', version: VERSION, color: 'rgb(99, 61, 214)',
    onToggle: () => {
      if (!alive()) return;
      settings.enabled = !settings.enabled;
      if (hasChrome) chrome.storage.sync.set({ enabled: settings.enabled });
      lastAction = settings.enabled ? 'enabled' : 'disabled';
      scheduleScan();
    },
  }) : null;
  let badgeFallback = null;
  let clickBound = false;
  function onBadgeClickFallback() {
    if (!alive()) return;
    settings.enabled = !settings.enabled;
    if (hasChrome) chrome.storage.sync.set({ enabled: settings.enabled });
    lastAction = settings.enabled ? 'enabled' : 'disabled';
    scheduleScan();
  }
  function renderBadge(pending) {
    if (badgeApi) {
      badgeApi.render({ enabled: settings.enabled, count: approvedCount, held: holds.size, heldDetail: [...holds.values()].join(' | '), pending, lastAction, version: VERSION, mode: settings.mode });
      return;
    }
    if (!document.documentElement) return;
    if (!badgeFallback || !badgeFallback.isConnected) {
      badgeFallback = document.getElementById(MARKER + '-badge');
      if (!badgeFallback) {
        badgeFallback = document.createElement('div');
        badgeFallback.id = MARKER + '-badge';
        badgeFallback.style.cssText = 'position:fixed;right:12px;bottom:90px;z-index:2147483647;font:12px/1.4 -apple-system,system-ui,sans-serif;padding:4px 9px;border-radius:999px;cursor:pointer;user-select:none;box-shadow:0 1px 4px rgba(0,0,0,.25);opacity:.85;color:#fff';
        badgeFallback.title = 'Muse Auto-Approve v' + VERSION + ': click to toggle';
        document.documentElement.appendChild(badgeFallback);
      }
      clickBound = false;
    }
    if (!clickBound) { badgeFallback.addEventListener('click', onBadgeClickFallback); clickBound = true; }
    const held = holds.size;
    const text = 'Muse auto-approve: ' + (settings.enabled ? 'ON' : 'OFF') + ' · ' + approvedCount + (held ? ' · held ' + held : '');
    if (badgeFallback.textContent !== text) badgeFallback.textContent = text;
    const bg = settings.enabled ? 'rgb(99, 61, 214)' : 'rgb(95, 99, 104)';
    if (badgeFallback.style.backgroundColor !== bg) badgeFallback.style.background = bg;
    if (badgeFallback.dataset.pending !== String(pending)) badgeFallback.dataset.pending = String(pending);
    if (badgeFallback.dataset.held !== [...holds.values()].join(' | ')) badgeFallback.dataset.held = [...holds.values()].join(' | ');
    if (badgeFallback.dataset.last !== lastAction) badgeFallback.dataset.last = lastAction;
    if (badgeFallback.dataset.version !== VERSION) badgeFallback.dataset.version = VERSION;
    if (badgeFallback.dataset.mode !== settings.mode) badgeFallback.dataset.mode = settings.mode;
  }

  // ---------- scheduling ----------
  let pendingScan = null, observer = null, intervalId = null;
  const scheduler = RT ? RT.createScheduler({
    scheduleMs: 250, intervalMs: 1500, onScan: () => scan(),
    shadowRoots: true,
    attributeFilter: ['aria-expanded', 'aria-disabled', 'disabled', 'data-maa-state', 'data-hatch-approval-surface'],
    badgeId: MARKER + '-badge', nudgeId: MARKER + '-nudge',
    isBadgeElement: () => false,
    isIgnoredNode: (n) => {
      const el = n && (n.nodeType === 1 ? n : n.parentElement);
      if (el && (badgeApi && badgeApi.element() && (el === badgeApi.element() || badgeApi.element().contains(el)))) return true;
      if (el && badgeFallback && (el === badgeFallback || badgeFallback.contains(el))) return true;
      const t = document.getElementById(MARKER + '-nudge');
      return !!(el && t && (el === t || t.contains(el)));
    },
  }) : null;
  const observedRoots = scheduler ? null : new WeakSet();
  function scheduleScan() {
    if (scheduler) { scheduler.schedule(); return; }
    if (pendingScan) return;
    pendingScan = setTimeout(() => { pendingScan = null; scan(); }, 250);
  }
  function isBadgeNodeFallback(n) {
    const el = n && (n.nodeType === 1 ? n : n.parentElement);
    if (el && badgeFallback && (el === badgeFallback || badgeFallback.contains(el))) return true;
    const t = document.getElementById(MARKER + '-nudge');
    return !!(el && t && (el === t || t.contains(el)));
  }
  function onMutationsFallback(records) {
    for (const rec of records) {
      if (isBadgeNodeFallback(rec.target)) continue;
      if (rec.type === 'attributes' && rec.target === badgeFallback) continue;
      scheduleScan();
      return;
    }
  }
  function observeShadowRoots() {
    if (scheduler) { scheduler.observeRoots(); return; }
    for (const r of allRoots()) {
      if (observedRoots.has(r) || r === document) continue;
      observedRoots.add(r);
      observer.observe(r, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ['aria-expanded', 'aria-disabled', 'disabled', 'data-maa-state'] });
    }
  }
  function cleanup() {
    if (scheduler) scheduler.stop();
    else {
      try { observer && observer.disconnect(); } catch (_) {}
      if (intervalId) clearInterval(intervalId);
      if (pendingScan) clearTimeout(pendingScan);
      intervalId = null; pendingScan = null;
    }
    if (badgeApi) badgeApi.destroy();
    else { const b = document.getElementById(MARKER + '-badge'); if (b) { try { b.removeEventListener('click', onBadgeClickFallback); } catch (_) {} } clickBound = false; }
    if (nudge) { try { nudge.stop(); } catch (_) {} }
  }
  if (RT) generation.setCleanup(cleanup);
  else window.__museAutoApproveCleanup = cleanup;

  function applySync(s) {
    settings = M.sanitizeSettings({ ...M.SETTINGS_DEFAULTS, ...s });
  }

  function start() {
    if (scheduler) scheduler.start();
    else {
      observer = new MutationObserver(onMutationsFallback);
      observer.observe(document.documentElement, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ['aria-expanded', 'aria-disabled', 'disabled', 'data-maa-state', 'data-hatch-approval-surface'] });
      intervalId = setInterval(scan, 1500);
    }
    if (!hasChrome) { scan(); return; }
    Promise.all([
      chrome.storage.sync.get(null),
      chrome.storage.local.get({ allowOnce: [], maaApprovals: 0, maaEnabled: null }),
    ]).then(([sync, local]) => {
      // 1.0.0 of this extension stored its switch as local maaEnabled; carry it over once.
      if (sync.enabled === undefined && typeof local.maaEnabled === 'boolean') sync.enabled = local.maaEnabled;
      applySync(sync);
      allowOnce = Array.isArray(local.allowOnce) ? local.allowOnce : [];
      approvedCount = Number(local.maaApprovals) || 0;
      scan();
    }).catch(() => scan());
    chrome.storage.onChanged.addListener((ch, area) => {
      if (area === 'sync') {
        for (const k of Object.keys(M.SETTINGS_DEFAULTS)) if (ch[k]) settings[k] = ch[k].newValue ?? M.SETTINGS_DEFAULTS[k];
        settings = M.sanitizeSettings(settings);
      }
      if (area === 'local') {
        if (ch.allowOnce) { allowOnce = ch.allowOnce.newValue || []; for (const k of [...usedOnce]) if (!allowOnce.includes(k)) usedOnce.delete(k); }
      }
      blockedBanner = { text: '', at: 0 };
      lastReviewAt = 0;
      scheduleScan();
    });
  }
  start();
})();
