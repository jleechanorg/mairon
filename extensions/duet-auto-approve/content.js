'use strict';

// Duet Auto-Approve 1.0.0 content script (isolated world) for claude.ai (Claude / Claude Duet).
// Finds approval prompts semantically: a container (role=dialog / alertdialog / approval-card /
// compact message card) that pairs an allow-type button (Always allow, Allow once, Allow, Approve,
// Confirm, Authorize...) with a deny/cancel button or explicit approval wording. Decides with
// DAA.chooseTarget (strict denylist), then clicks once with cooldown + per-card dedup.
(() => {
  const D = typeof DAA !== 'undefined' ? DAA : null;
  if (!D || typeof document === 'undefined' || typeof window === 'undefined') return;

  const VERSION = D.VERSION;
  const MARKER = 'duet-auto-approve';
  const BUTTON_SELECTOR = 'button, [role="button"], input[type="button"], input[type="submit"]';
  const DIALOG_SELECTOR = '[role="dialog"], [role="alertdialog"], dialog';
  const APPROVAL_CARD_SELECTOR = '[class*="approval-card"], [data-approval-card], [data-testid*="approval"]';
  const MAX_UP = 12;
  const MAX_CARD_TEXT = 2500;
  const MAX_CLICKS_PER_CARD = 3;
  const RETRY_AFTER_MS = 6000;
  const SCAN_MS = 1500;
  const SYNC_KEYS = ['enabled', 'mode', 'preferAlways', 'cooldownMs'];

  // One live instance per page, even if the extension is reloaded or injected twice.
  const GEN = (Number(window.__duetAutoApproveGen) || 0) + 1;
  window.__duetAutoApproveGen = GEN;
  if (typeof window.__duetAutoApproveCleanup === 'function') { try { window.__duetAutoApproveCleanup(); } catch (_) {} }

  let settings = { ...D.SETTINGS_DEFAULTS };
  let approvedCount = 0;
  let heldCount = 0;
  let lastAction = 'idle';
  let lastClickAt = 0;
  const nodeState = new WeakMap();            // card element -> { key, clicks, at }
  const keyState = new Map();                 // card key -> { clicks, at } (survives re-render as a new node)
  const holds = new Map();                    // card key -> reason
  const store = (typeof chrome !== 'undefined' && chrome.storage) ? chrome.storage : null;

  const superseded = () => (Number(window.__duetAutoApproveGen) || GEN) !== GEN;

  function parentOf(node) {
    if (!node) return null;
    if (node.parentElement) return node.parentElement;
    const root = node.getRootNode && node.getRootNode();
    return root && root.host ? root.host : null;
  }
  function allRoots(root = document) {
    const roots = [root];
    for (const el of root.querySelectorAll('*')) if (el.shadowRoot) roots.push(...allRoots(el.shadowRoot));
    return roots;
  }
  const qsa = (sel) => allRoots().flatMap(r => [...r.querySelectorAll(sel)]);

  function labelOf(el) {
    const t = el.tagName === 'INPUT' ? el.value : (el.innerText || el.textContent || '');
    return D.cleanLabel(t || el.getAttribute('aria-label') || el.getAttribute('title') || '');
  }
  function cardText(el) {
    return D.cleanText(el.innerText || el.textContent || '');
  }
  function visible(el) {
    if (!el || !el.isConnected) return false;
    if (el.disabled || el.getAttribute('aria-disabled') === 'true' || el.getAttribute('aria-hidden') === 'true') return false;
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return false;
    const s = getComputedStyle(el);
    return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
  }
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
      if (store) { try { store.local.set({ duaApprovals: approvedCount }); } catch (_) {} }
    }
    for (const k of [...holds.keys()]) if (!liveKeys.has(k)) holds.delete(k);
    heldCount = holds.size;
    if (keyState.size > 500) for (const [k, v] of keyState) if (now - v.at > 10 * 60 * 1000) keyState.delete(k);
    renderBadge(pending);
  }

  // ---------- badge ----------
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
  function renderBadge(pending) {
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
      badge.title = 'Duet Auto-Approve v' + VERSION + ': click to toggle';
      clickBound = false;
    }
    if (!clickBound) { badge.addEventListener('click', onBadgeClick); clickBound = true; }
    // Only write when values actually differ, so unchanged scans cause no DOM mutations (no flashing).
    const text = 'Duet auto-approve: ' + (settings.enabled ? 'ON' : 'OFF') + ' · ' + approvedCount + (heldCount ? ' · held ' + heldCount : '');
    if (badge.textContent !== text) badge.textContent = text;
    const bg = settings.enabled ? 'rgb(193, 95, 60)' : 'rgb(95, 99, 104)';
    if (badge.style.backgroundColor !== bg) badge.style.backgroundColor = bg;
    if (badge.style.color !== 'rgb(255, 255, 255)') badge.style.color = 'rgb(255, 255, 255)';
    if (badge.dataset.pending !== String(pending)) badge.dataset.pending = String(pending);
    if (badge.dataset.last !== lastAction) badge.dataset.last = lastAction;
    if (badge.dataset.version !== VERSION) badge.dataset.version = VERSION;
  }

  // ---------- scheduling ----------
  let timer = null;
  let intervalId = null;
  let observer = null;
  function schedule() { if (timer) return; timer = setTimeout(() => { timer = null; scan(); }, 250); }
  function isBadgeNode(n) {
    if (!n) return false;
    const el = n.nodeType === 1 ? n : n.parentElement;
    const b = badge && badge.isConnected ? badge : document.getElementById(MARKER + '-badge');
    return Boolean(b && el && (el === b || b.contains(el)));
  }
  function onMutations(records) {
    for (const rec of records) {
      if (isBadgeNode(rec.target)) continue;
      if (rec.type === 'childList') {
        const changed = [...rec.addedNodes, ...rec.removedNodes];
        if (changed.length && changed.every(n => n.nodeType === 1 && n.id === MARKER + '-badge')) continue;
      }
      schedule();
      return;
    }
  }
  function cleanup() {
    try { observer && observer.disconnect(); } catch (_) {}
    if (intervalId) { clearInterval(intervalId); intervalId = null; }
    if (timer) { clearTimeout(timer); timer = null; }
    const b = document.getElementById(MARKER + '-badge');
    if (b) { try { b.removeEventListener('click', onBadgeClick); } catch (_) {} }
    clickBound = false;
  }
  window.__duetAutoApproveCleanup = cleanup;
  window.__duetAutoApproveVersion = VERSION;

  function applySync(raw) { settings = D.sanitizeSettings({ ...settings, ...raw }); }

  function start() {
    observer = new MutationObserver(onMutations);
    observer.observe(document.documentElement, { childList: true, subtree: true, characterData: true });
    intervalId = setInterval(scan, SCAN_MS);
    if (!store) { scan(); return; }
    Promise.all([
      store.sync.get(SYNC_KEYS),
      store.local.get({ duaApprovals: 0 }),
    ]).then(([sync, local]) => {
      settings = D.sanitizeSettings(sync || {});
      approvedCount = Math.max(approvedCount, Number(local.duaApprovals) || 0);
      scan();
    }).catch(() => scan());
    store.onChanged.addListener((ch, area) => {
      if (area === 'sync') {
        const next = { ...settings };
        for (const k of SYNC_KEYS) if (ch[k]) next[k] = ch[k].newValue;
        settings = D.sanitizeSettings(next);
      }
      schedule();
    });
  }
  start();
})();
