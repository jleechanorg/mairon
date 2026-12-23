'use strict';

// Shared approval-runtime scaffolding for all auto-approve extensions.
// Extracts the DOM helpers, one-live-instance generation guard, badge controller and
// MutationObserver/interval scheduler that the semantic (Dot/Duet), Muse and Gemini
// runtimes previously duplicated. Classic script: exposes ApprovalRuntime on globalThis
// and module.exports for node --test.
const ApprovalRuntime = (() => {
  function parentOf(node) {
    if (!node) return null;
    if (node.parentElement) return node.parentElement;
    const root = node.getRootNode && node.getRootNode();
    return root && root.host ? root.host : null;
  }
  function allRoots(root) {
    const start = root || document;
    const roots = [start];
    for (const el of start.querySelectorAll('*')) if (el.shadowRoot) roots.push(...allRoots(el.shadowRoot));
    return roots;
  }
  function qsa(sel, root) {
    return allRoots(root).flatMap(r => [...r.querySelectorAll(sel)]);
  }
  function visible(el) {
    if (!el || !el.isConnected) return false;
    if (el.disabled || el.getAttribute('aria-disabled') === 'true' || el.getAttribute('aria-hidden') === 'true') return false;
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return false;
    const s = getComputedStyle(el);
    return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
  }

  // One live instance per page, even if the extension is reloaded or injected twice.
  // options: { genKey, cleanupKey, versionKey, version }
  function createGeneration(options) {
    const opts = options || {};
    const GEN = (Number(window[opts.genKey]) || 0) + 1;
    window[opts.genKey] = GEN;
    if (typeof window[opts.cleanupKey] === 'function') { try { window[opts.cleanupKey](); } catch (_) {} }
    if (opts.versionKey) window[opts.versionKey] = opts.version;
    return {
      gen: GEN,
      superseded: () => (Number(window[opts.genKey]) || GEN) !== GEN,
      setCleanup: (fn) => { window[opts.cleanupKey] = fn; },
    };
  }

  // Badge controller. Only touches the DOM when a value actually changes (no flashing).
  // Reads and watches chrome.storage.local.nudgeSentCount so every badge shows nudges sent beside count.
  // options: { id, title, prefix, version, color, positionStyle, onToggle, onRender }
  function createBadge(options) {
    const opts = options || {};
    const id = opts.id;
    const positionStyle = typeof opts.positionStyle === 'string' && opts.positionStyle.trim()
      ? opts.positionStyle.trim()
      : 'right:12px;bottom:90px;';
    const NUDGE_SENT_KEY = 'nudgeSentCount';
    let badge = null;
    let clickBound = false;
    let storageBound = false;
    let nudgeCount = 0;
    let lastState = null;
    function sanitizeCount(v) {
      const n = Number(v);
      return Number.isFinite(n) && n > 0 ? Math.floor(n) : 0;
    }
    function onStorageChange(ch, area) {
      if (area !== 'local' || !ch || !ch[NUDGE_SENT_KEY]) return;
      const next = sanitizeCount(ch[NUDGE_SENT_KEY].newValue);
      if (next !== nudgeCount) {
        nudgeCount = next;
        if (lastState) render(lastState);
      }
    }
    function bindNudgeStorage() {
      if (storageBound) return;
      if (typeof chrome === 'undefined' || !chrome.storage || !chrome.storage.local) return;
      storageBound = true;
      let syncDone = false;
      let applied = false;
      const apply = (raw) => {
        if (applied) return;
        applied = true;
        const next = sanitizeCount(raw && raw[NUDGE_SENT_KEY]);
        if (next !== nudgeCount) {
          nudgeCount = next;
          if (syncDone && lastState) render(lastState);
        }
      };
      try {
        const res = chrome.storage.local.get({ [NUDGE_SENT_KEY]: 0 }, apply);
        if (res && typeof res.then === 'function') res.then(apply).catch(() => {});
      } catch (_) {}
      syncDone = true;
      try {
        if (chrome.storage.onChanged && chrome.storage.onChanged.addListener) {
          chrome.storage.onChanged.addListener(onStorageChange);
        }
      } catch (_) {}
    }
    function onBadgeClick(e) {
      if (e && e.preventDefault) e.preventDefault();
      if (e && e.stopPropagation) e.stopPropagation();
      if (typeof opts.onToggle === 'function') opts.onToggle();
    }
    function ensure() {
      if (!document.documentElement || window !== window.top) return null;
      if (!badge || !badge.isConnected) {
        badge = document.getElementById(id);
        if (!badge) {
          badge = document.createElement('div');
          badge.id = id;
          document.documentElement.appendChild(badge);
        }
        badge.setAttribute('data-' + opts.marker, 'badge');
        badge.setAttribute('role', 'button');
        badge.style.cssText = 'position:fixed;' + positionStyle + 'z-index:2147483647;font:12px/1.4 -apple-system,system-ui,sans-serif;padding:4px 9px;border-radius:999px;cursor:pointer;user-select:none;box-shadow:0 1px 4px rgba(0,0,0,.25);opacity:.85';
        badge.title = opts.title;
        clickBound = false;
      }
      if (!clickBound) { badge.addEventListener('click', onBadgeClick); clickBound = true; }
      return badge;
    }
    // state: { enabled, count, nudges, held, pending, lastAction, mode, extra }
    function render(state) {
      const b = ensure();
      if (!b) return;
      const s = state || {};
      lastState = s;
      if (!storageBound) bindNudgeStorage();
      const nudgeVal = s.nudges !== undefined ? sanitizeCount(s.nudges) : nudgeCount;
      const text = opts.prefix + (s.enabled ? 'ON' : 'OFF') + ' · ' + (s.count || 0) + ' · nudges: ' + nudgeVal + (s.held ? ' · held ' + s.held : '');
      if (b.textContent !== text) b.textContent = text;
      const bg = s.enabled ? opts.color : 'rgb(95, 99, 104)';
      if (b.style.backgroundColor !== bg) b.style.backgroundColor = bg;
      if (b.style.color !== 'rgb(255, 255, 255)') b.style.color = 'rgb(255, 255, 255)';
      if (b.dataset.nudges !== String(nudgeVal)) b.dataset.nudges = String(nudgeVal);
      if (s.pending !== undefined && b.dataset.pending !== String(s.pending)) b.dataset.pending = String(s.pending);
      if (s.lastAction !== undefined && b.dataset.last !== s.lastAction) b.dataset.last = s.lastAction;
      if (s.version !== undefined && b.dataset.version !== s.version) b.dataset.version = s.version;
      if (s.mode !== undefined && b.dataset.mode !== s.mode) b.dataset.mode = s.mode;
      if (s.heldDetail !== undefined && b.dataset.held !== s.heldDetail) b.dataset.held = s.heldDetail;
      if (s.sidebarWaiting !== undefined && b.dataset.sidebarWaiting !== String(s.sidebarWaiting)) b.dataset.sidebarWaiting = String(s.sidebarWaiting);
      if (typeof opts.onRender === 'function') opts.onRender(b, s);
    }
    function destroy() {
      if (badge) { try { badge.removeEventListener('click', onBadgeClick); } catch (_) {} }
      clickBound = false;
      if (storageBound && typeof chrome !== 'undefined' && chrome.storage && chrome.storage.onChanged && chrome.storage.onChanged.removeListener) {
        try { chrome.storage.onChanged.removeListener(onStorageChange); } catch (_) {}
      }
      storageBound = false;
      lastState = null;
    }
    function element() { return badge && badge.isConnected ? badge : document.getElementById(id); }
    return { render, destroy, element, getId: () => id };
  }

  // MutationObserver + interval scheduler with badge/nudge mutation ignoring.
  // options: { scheduleMs, intervalMs, onScan, isIgnoredNode, attributeFilter, shadowRoots }
  function createScheduler(options) {
    const opts = options || {};
    const scheduleMs = opts.scheduleMs || 250;
    let timer = null;
    let intervalId = null;
    let observer = null;
    const observedRoots = new WeakSet();
    function schedule() {
      if (timer) return;
      timer = setTimeout(() => { timer = null; opts.onScan(); }, scheduleMs);
    }
    function ignored(n) {
      if (typeof opts.isIgnoredNode === 'function' && opts.isIgnoredNode(n)) return true;
      const el = n && (n.nodeType === 1 ? n : n.parentElement);
      return false;
    }
    function observeRoots() {
      if (!opts.shadowRoots || !observer) return;
      for (const r of allRoots()) {
        if (observedRoots.has(r) || r === document) continue;
        observedRoots.add(r);
        observer.observe(r, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: opts.attributeFilter || ['aria-expanded', 'aria-disabled', 'disabled'] });
      }
    }
    function start() {
      observer = new MutationObserver((records) => {
        for (const rec of records) {
          if (ignored(rec.target)) continue;
          if (rec.type === 'attributes' && rec.target && opts.isBadgeElement && opts.isBadgeElement(rec.target)) continue;
          if (rec.type === 'childList') {
            const changed = [...rec.addedNodes, ...rec.removedNodes];
            if (changed.length && changed.every(n => n.nodeType === 1 && (n.id === opts.badgeId || n.id === opts.nudgeId))) continue;
          }
          schedule();
          return;
        }
      });
      observer.observe(document.documentElement, { childList: true, subtree: true, characterData: true, attributes: !!opts.attributeFilter, attributeFilter: opts.attributeFilter });
      intervalId = setInterval(opts.onScan, opts.intervalMs || 1500);
    }
    function stop() {
      try { observer && observer.disconnect(); } catch (_) {}
      if (intervalId) { clearInterval(intervalId); intervalId = null; }
      if (timer) { clearTimeout(timer); timer = null; }
    }
    return { start, stop, schedule, observeRoots };
  }

  // Shared approval-dialog context phrases (single source of truth for SemanticApprover and Gemini).
  const APPROVAL_CONTEXT_PARTS = [
    'approv', 'permission', 'allow .{0,60}(to|access)', 'wants? to', 'would like to', 'is asking',
    'asks? (for|to)', 'request(s|ing)? (access|permission|approval)',
    'confirm (this |the )?(action|request|tool|command|operation)', 'connector', 'connect to',
    'authori[sz]e', 'grant', 'access to', 'tool call', 'run (this )?command', 'execute', 'do you want',
    'let .{0,40} (use|access|run|connect)', 'needs? (your )?(approval|permission)', 'elicitation',
    'turn on network access', 'enable network access', 'network access for remote computer',
  ];
  const APPROVAL_CONTEXT_RE = new RegExp('(' + APPROVAL_CONTEXT_PARTS.join('|') + ')', 'i');
  function hasApprovalContext(text) {
    return APPROVAL_CONTEXT_RE.test(String(text || '').replace(/\s+/g, ' ').trim());
  }
  function isApprovalCardPair(card, labelFn) {
    if (!card || typeof card.querySelectorAll !== 'function') return false;
    const t = String(card.innerText || card.textContent || '');
    if (!t || t.length > 2000) return false;
    if (!hasApprovalContext(t)) return false;
    const buttons = [...card.querySelectorAll('button, [role="button"]')];
    const lbl = (b) => String(labelFn ? labelFn(b) : (b.innerText || b.textContent || b.getAttribute('aria-label') || '')).replace(/\s+/g, ' ').trim().toLowerCase();
    const hasAllow = buttons.some((b) => lbl(b) === 'allow');
    const hasDeny = buttons.some((b) => {
      const l = lbl(b);
      return l === "don't allow" || l === "don\u2019t allow" || l === 'deny';
    });
    return hasAllow && hasDeny;
  }

  return { parentOf, allRoots, qsa, visible, createGeneration, createBadge, createScheduler, APPROVAL_CONTEXT_PARTS, hasApprovalContext, isApprovalCardPair };
})();

if (typeof globalThis !== 'undefined') globalThis.ApprovalRuntime = ApprovalRuntime;
if (typeof module !== 'undefined' && module.exports) module.exports = ApprovalRuntime;
