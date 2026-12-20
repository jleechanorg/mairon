'use strict';

// Muse Auto-Approve 2.0.0 page bridge (MAIN world).
// The isolated content script cannot read React internals, so this marks each Muse approval card,
// combined-card item, and panel preview with DOM attributes the content script reads:
//   data-maa-approval-id, data-maa-policy, data-maa-site, data-maa-host, data-maa-purchase,
//   data-maa-state (clean | anomalous) and per-button data-maa-option-kind / -label-kind / -scope,
//   plus data-maa-pending (all pending approval ids) on <html>.
// Content script asks for a synchronous re-mark by setting data-maa-mark-request and dispatching "maa-mark";
// the bridge echoes the token in data-maa-marked.
(() => {
  const CARD_SELECTOR = '[data-testid="hatch-inline-approval-card"]';
  const ITEM_SELECTOR = CARD_SELECTOR + ', [aria-expanded]';
  const CHAT_CARD_SELECTOR = CARD_SELECTOR + '[data-hatch-approval-surface="chat"]';
  const BACKGROUND_SELECTOR = '[data-hatch-background-approval-surface="true"]';
  const MENU_SELECTOR = '[aria-haspopup="menu"]';
  const MAX_UP = 12;
  const KEY_UP = 24;
  const MAX_FIBERS = 50000;
  const PURCHASE_RE = /(?:\b(?:purchase|purchases|payment|payments|billing|subscribe|subscription|stripe|paypal|invoice|credit card|debit card|place (?:an )?order|pay now)\b|(?:proceed|go)\s+to\s+checkout\b|\bcheckout\s+(?:page|screen|now|and pay)\b)/i;
  const MARK_EVENT = 'maa-mark';
  const MARK_REQUEST_ATTR = 'data-maa-mark-request';
  const MARKED_ATTR = 'data-maa-marked';
  const OPTION_ATTRS = { kind: 'data-maa-option-kind', labelKind: 'data-maa-label-kind', scope: 'data-maa-scope' };
  const DECISION_KEY_RE = /^(.+)-cta-(\d+)-([a-z_]+)$/;
  let timer = null;
  let queryClient = null;

  function fiberOf(el) {
    const key = Object.keys(el).find(k => k.startsWith('__reactFiber$'));
    return key ? el[key] : null;
  }
  const isApproval = v => !!v && typeof v === 'object' && typeof v.approvalId === 'string';

  function approvalsInProps(fiber) {
    const props = fiber && fiber.memoizedProps;
    if (!props || typeof props !== 'object') return null;
    for (const v of Object.values(props)) {
      if (isApproval(v)) return [v];
      if (Array.isArray(v) && v.length && v.every(isApproval)) return v;
    }
    return null;
  }

  // Is this fiber the currently committed one (or its alternate)?
  function isCurrent(fiber) {
    if (!fiber) return false;
    if (!fiber.return) {
      const root = fiber.stateNode && fiber.stateNode.current;
      return !root || root === fiber || root === fiber.alternate;
    }
    const parent = fiber.return.alternate && fiber.return.alternate.child && !childHas(fiber.return, fiber) ? fiber.return.alternate : fiber.return;
    return childHas(parent, fiber) || childHas(fiber.return, fiber);
  }
  function childHas(parent, fiber) {
    let steps = 0;
    for (let c = parent && parent.child; c && steps < MAX_FIBERS; c = c.sibling, steps++) {
      if (c === fiber || c === fiber.alternate) return true;
    }
    return false;
  }

  function approvalsOfFiber(start) {
    let f = start;
    for (let i = 0; f && i < MAX_UP + KEY_UP; i++) {
      const a = approvalsInProps(f);
      if (a) return a;
      if (!f.return) return [];
      f = f.return;
    }
    return f ? [] : null;
  }

  function destinationOf(approval) {
    const m = String(approval.payloadPreview ?? '').match(/^Destination:\s*(\S+)/m);
    if (!m) return '';
    try { return new URL(m[1]).hostname; } catch { return ''; }
  }
  const hasValue = v => v !== null && v !== undefined && v !== false && v !== '' && !(Array.isArray(v) && !v.length);

  function isPurchaseApproval(approval) {
    if (!approval || typeof approval !== 'object') return false;
    if (Object.keys(approval).some(k => PURCHASE_RE.test(k) && hasValue(approval[k]))) return true;
    const p = approval.serverPresentation;
    if (!p || typeof p !== 'object') return false;
    return PURCHASE_RE.test(String(p.payloadType ?? '')) || p.paymentProvider != null || p.purchasePreapproval != null;
  }

  function marksOf(approvals) {
    if (!approvals) return null;
    const one = approvals.length === 1 ? approvals[0] : null;
    return {
      approvalId: one ? one.approvalId : '',
      policy: one ? String(one.policySubject || '') : '',
      site: one ? destinationOf(one) : '',
      host: one && typeof one.host === 'string' ? one.host : '',
      purchase: approvals.some(isPurchaseApproval),
      found: approvals.length > 0,
    };
  }

  function decisionKeyOf(start) {
    let f = start;
    for (let i = 0; f && i < KEY_UP; i++) {
      if (typeof f.key === 'string' && f.key.includes('-cta-')) return f.key;
      if (approvalsInProps(f) || !f.return) return null;
      f = f.return;
    }
    return null;
  }

  const optionText = v => (v == null || v === '' ? '' : typeof v === 'string' ? v : '?');
  const markOf = o => ({ kind: optionText(o.kind), labelKind: optionText(o.label && o.label.kind), scope: optionText(o.label && o.label.scope) });

  function optionMarks(approval, buttons) {
    const id = approval.approvalId;
    const reads = buttons.map(b => { const fiber = fiberOf(b); return { key: fiber ? decisionKeyOf(fiber) : null }; });
    const none = { state: '', marks: buttons.map(() => null) };
    if (reads.every(r => r.key === null)) return none;
    const options = approval.serverPresentation && approval.serverPresentation.decisionOptions;
    if (!Array.isArray(options)) return none;
    let anomalous = false, keyed = 0;
    const marks = reads.map(({ key }) => {
      if (key === null) return null;
      const m = key.match(DECISION_KEY_RE);
      const option = m && m[1] === id ? options[Number(m[2])] : null;
      if (!option || typeof option.kind !== 'string' || option.kind !== m[3]) { anomalous = true; return null; }
      keyed++;
      return markOf(option);
    });
    if (!keyed) anomalous = true;
    return { state: anomalous ? 'anomalous' : 'clean', marks };
  }

  function setAttr(el, name, value) {
    if (!value) { if (el.hasAttribute(name)) el.removeAttribute(name); }
    else if (el.getAttribute(name) !== value) el.setAttribute(name, value);
  }
  function writeOption(button, mark) {
    for (const [field, name] of Object.entries(OPTION_ATTRS)) setAttr(button, name, mark ? mark[field] : '');
  }
  const onChatCard = el => !!el.closest(CHAT_CARD_SELECTOR) && !el.closest(BACKGROUND_SELECTOR);

  function markOptions(el, approvals) {
    const buttons = [...el.querySelectorAll('button')].filter(b => !b.matches(MENU_SELECTOR));
    let result;
    if (!onChatCard(el) || !approvals || approvals.length !== 1) result = { state: '', marks: null };
    else result = optionMarks(approvals[0], buttons);
    if (result.marks) buttons.forEach((b, i) => writeOption(b, result.marks[i]));
    setAttr(el, 'data-maa-state', result.state);
  }

  function markItem(el) {
    let approvals = null, marks = null;
    try {
      const fiber = fiberOf(el);
      // No React data for this node (not a React page, or fixture): leave existing markers alone.
      if (!fiber) return false;
      approvals = isCurrent(fiber) ? approvalsOfFiber(fiber) : null;
      marks = marksOf(approvals);
    } catch (err) {
      marks = null;
      console.warn('[MuseAutoApprove] bridge read failed', err);
    }
    setAttr(el, 'data-maa-approval-id', marks && marks.approvalId);
    setAttr(el, 'data-maa-policy', marks && marks.policy);
    setAttr(el, 'data-maa-site', marks && marks.site);
    setAttr(el, 'data-maa-host', marks && marks.host);
    setAttr(el, 'data-maa-purchase', marks && marks.purchase ? '1' : '');
    try { markOptions(el, approvals); } catch (err) {
      for (const b of el.querySelectorAll('button')) writeOption(b, null);
      setAttr(el, 'data-maa-state', onChatCard(el) ? 'anomalous' : '');
    }
    return !!(marks && marks.found);
  }

  function markOnRequest(event) {
    const el = event.target;
    if (!(el instanceof Element)) return;
    markItem(el);
    const token = el.getAttribute(MARK_REQUEST_ATTR);
    if (token) el.setAttribute(MARKED_ATTR, token);
  }

  function findQueryClient() {
    for (const el of document.querySelectorAll('*')) {
      let f = fiberOf(el);
      for (let i = 0; f && i < 60; i++, f = f.return) {
        const v = f.memoizedProps && f.memoizedProps.value;
        if (v && typeof v.getQueryCache === 'function') return v;
      }
      if (queryClient) break;
    }
    return null;
  }

  function markPending() {
    try {
      queryClient = queryClient || findQueryClient();
      const q = queryClient && queryClient.getQueryCache().getAll().find(q => Array.isArray(q.state && q.state.data && q.state.data.pending) && Array.isArray(q.state.data.recent));
      if (!q) { document.documentElement.removeAttribute('data-maa-pending'); return; }
      const ids = q.state.data.pending.filter(a => isApproval(a) && !a.decidedAtMs).map(a => a.approvalId).join(' ');
      setAttr(document.documentElement, 'data-maa-pending', ids || ' ');
    } catch (_) { /* ignore */ }
  }

  function update() {
    timer = null;
    try {
      for (const card of document.querySelectorAll(CARD_SELECTOR)) {
        markItem(card);
        for (const item of card.querySelectorAll('[aria-expanded]')) markItem(item);
      }
      for (const preview of document.querySelectorAll(ITEM_SELECTOR)) if (!preview.closest(CARD_SELECTOR)) markItem(preview);
      markPending();
    } catch (e) {
      console.warn('[MuseAutoApprove] bridge failed', e);
    }
  }
  function schedule() { if (!timer) timer = setTimeout(update, 50); }

  if (typeof window === 'undefined') return;
  if (window.__museAutoApproveBridge) return;
  window.__museAutoApproveBridge = true;
  document.addEventListener(MARK_EVENT, markOnRequest, true);
  new MutationObserver(schedule).observe(document.documentElement, { childList: true, subtree: true });
  setInterval(update, 2000);
  schedule();
})();
