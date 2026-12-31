'use strict';

// Shared optional nudge mode for all auto-approve extensions.
// When enabled, once every N minutes (default 30) it types and sends a message into the
// page's chat composer: review the last H hours (default 4) of asks and keep working until
// the goals are truly complete, or send a configured global / per-assistant custom message.
// Classic script: exposes NudgeMode on globalThis and module.exports for node --test.
const NudgeMode = (() => {
  const DEFAULTS = { enabled: false, everyMin: 30, windowHours: 4, customMessage: '', assignments: {} };
  const DEFAULT_MESSAGE_TEMPLATE = 'Review the last {span} of asks. Your cloud autonomy window stays open. Follow CLOUD_ASSISTANT_SOUL.md. Continue authorized work, including merges and deployments already covered by repository or owner approval. Keep unblocked work moving when another task is held. Respect a specific live owner stop or a real approval gate for new spend, credentials, destructive changes, force-pushes or external sends. All payments need authority. Commit and push your branch every 5 minutes.';
  const DEFAULT_WORKERS_MESSAGE_TEMPLATE = DEFAULT_MESSAGE_TEMPLATE + ' Use up to {workers} available internal workers. You still own and finish the primary work.';
  const LIMITS = {
    everyMinMin: 1,
    everyMinMax: 1440,
    windowHoursMin: 1,
    windowHoursMax: 24,
    customMessageMax: 2000,
    assignmentKeyMax: 240,
    maxAssignments: 20,
    assignmentsJsonMaxBytes: 6500,
    maxLastAtKeys: 50,
    maxSentByKey: 50,
    maxPendingSends: 50,
  };
  const KEYS = {
    enabled: 'nudgeEnabled',
    everyMin: 'nudgeEveryMin',
    windowHours: 'nudgeWindowHours',
    customMessage: 'nudgeCustomMessage',
    assignments: 'nudgeAssignments',
    lastAt: 'nudgeLastAt',
    lastAtByKey: 'nudgeLastAtByKey',
    sentCount: 'nudgeSentCount',
    sentByKey: 'nudgeSentByKey',
    pendingSend: 'nudgePendingSend',
  };
  const STORAGE_AREA = 'sync';
  const CHECK_MS = 5000;
  const SEND_NOW_TYPE = 'nudge-now';
  // A nudge the site did not take stays in the composer. Its fingerprint counts for 10 minutes,
  // and the one automatic recovery waits a minute so a busy page can finish first.
  const PENDING_TTL_MS = 10 * 60 * 1000;
  const RECOVERY_DELAY_MS = 60 * 1000;
  // A reloaded page shows an empty composer for a moment before it restores the draft.
  const EMPTY_SETTLE_MS = 15 * 1000;

  function clampInt(value, min, max, fallback) {
    const n = Number(value);
    if (!Number.isFinite(n) || value === null || value === '') return fallback;
    return Math.min(max, Math.max(min, Math.round(n)));
  }

  function utf8Bytes(str) {
    if (typeof TextEncoder === 'function') return new TextEncoder().encode(str).length;
    try { return unescape(encodeURIComponent(str)).length; } catch (_) { return String(str).length * 2; }
  }

  function normalizeTargetKey(raw) {
    if (typeof raw !== 'string') return '';
    const trimmed = raw.trim();
    if (!trimmed) return '';
    if (/^https?:\/\//i.test(trimmed)) {
      try {
        const u = new URL(trimmed);
        const p = u.pathname.replace(/\/+$/, '');
        return (u.origin.toLowerCase() + (p ? p.toLowerCase() : '')).slice(0, LIMITS.assignmentKeyMax);
      } catch (_) {
        return trimmed.toLowerCase().slice(0, LIMITS.assignmentKeyMax);
      }
    }
    if (trimmed.startsWith('/')) {
      const noQuery = trimmed.split(/[?#]/)[0];
      const clean = noQuery === '/' ? '/' : noQuery.replace(/\/+$/, '') || '/';
      return clean.toLowerCase().slice(0, LIMITS.assignmentKeyMax);
    }
    return trimmed.replace(/\s+/g, ' ').toLowerCase().slice(0, LIMITS.assignmentKeyMax);
  }

  function pageKey(url) {
    if (typeof url !== 'string') return '';
    const trimmed = url.trim();
    if (!/^https?:\/\//i.test(trimmed)) return '';
    try {
      const u = new URL(trimmed);
      const p = u.pathname.replace(/\/+$/, '');
      return (u.origin.toLowerCase() + (p ? p.toLowerCase() : '')).slice(0, LIMITS.assignmentKeyMax);
    } catch (_) {
      return '';
    }
  }

  const UNSAFE_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
  const hasOwn = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);

  function sanitizeAssignments(raw) {
    const out = {};
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return out;
    let count = 0;
    for (const [rawKey, rawVal] of Object.entries(raw)) {
      if (count >= LIMITS.maxAssignments) break;
      const key = normalizeTargetKey(rawKey);
      if (!key || UNSAFE_KEYS.has(key) || typeof rawVal !== 'string') continue;
      const msg = rawVal.trim().slice(0, LIMITS.customMessageMax);
      if (!msg) continue;
      const candidate = { ...out, [key]: msg };
      if (utf8Bytes(JSON.stringify(candidate)) > LIMITS.assignmentsJsonMaxBytes) continue;
      if (!hasOwn(out, key)) count++;
      out[key] = msg;
    }
    return out;
  }

  function sanitize(raw) {
    const out = { ...DEFAULTS, assignments: {} };
    if (!raw || typeof raw !== 'object') return out;
    if (typeof raw.enabled === 'boolean') out.enabled = raw.enabled;
    out.everyMin = clampInt(raw.everyMin, LIMITS.everyMinMin, LIMITS.everyMinMax, DEFAULTS.everyMin);
    out.windowHours = clampInt(raw.windowHours, LIMITS.windowHoursMin, LIMITS.windowHoursMax, DEFAULTS.windowHours);
    if (typeof raw.customMessage === 'string') out.customMessage = raw.customMessage.trim().slice(0, LIMITS.customMessageMax);
    if (raw.assignments && typeof raw.assignments === 'object' && !Array.isArray(raw.assignments)) {
      out.assignments = sanitizeAssignments(raw.assignments);
    }
    return out;
  }

  function storageDefaults() {
    return toStorage(DEFAULTS);
  }

  function pickBestMatch(candidates) {
    if (!candidates.length) return null;
    candidates.sort((a, b) => (b.key.length - a.key.length) || a.key.localeCompare(b.key));
    return candidates[0];
  }

  // Resolve the highest-precedence per-assistant assignment for { url, title }.
  // Precedence: exact normalized URL > path-boundary URL prefix > path/URL match > title match.
  function resolveAssignment(settings, options) {
    const s = sanitize(settings);
    const entries = Object.entries(s.assignments);
    if (!entries.length) return null;
    const opts = options || {};
    const url = typeof opts.url === 'string' ? opts.url.trim() : '';
    const title = typeof opts.title === 'string' ? opts.title.trim() : '';
    const targetKey = normalizeTargetKey(opts.targetKey);
    if (!url && !title && !targetKey) return null;
    const pk = pageKey(url);
    const hrefLower = url.toLowerCase();
    const titleLower = title.toLowerCase();
    let pathname = '';
    if (pk) {
      try {
        const p = new URL(url).pathname.replace(/\/+$/, '');
        pathname = (p || '/').toLowerCase();
      } catch (_) {}
    }

    const tier1 = [];
    const tier2 = [];
    const tier3 = [];
    const tier4 = [];
    for (const [key, msg] of entries) {
      const isUrl = /^https?:\/\//.test(key);
      const isPath = key.startsWith('/');
      if ((pk && key === pk) || (targetKey && key === targetKey)) {
        tier1.push({ key, message: msg });
      } else if (pk && isUrl && pk.startsWith(key + '/')) {
        tier2.push({ key, message: msg });
      } else if (isPath && pathname && (pathname === key || (key === '/' ? true : pathname.startsWith(key + '/')))) {
        tier3.push({ key, message: msg });
      } else if (!isUrl && !isPath && hrefLower && hrefLower.includes(key)) {
        tier3.push({ key, message: msg });
      } else if (!isUrl && !isPath && titleLower && titleLower.includes(key)) {
        tier4.push({ key, message: msg });
      }
    }
    return pickBestMatch(tier1) || pickBestMatch(tier2) || pickBestMatch(tier3) || pickBestMatch(tier4);
  }

  function applyPlaceholders(template, windowHours, span, workers) {
    return template
      .replace(/\{hours\}/g, String(windowHours))
      .replace(/\{span\}/g, span)
      .replace(/\{workers\}/g, workers > 0 ? String(workers) : '');
  }

  function message(settings, options) {
    const s = sanitize(settings);
    const span = s.windowHours === 1 ? '1 hour' : s.windowHours + ' hours';
    const opts = options || {};
    const rawWorkers = Number(opts.workers);
    const workers = Number.isFinite(rawWorkers) && rawWorkers > 0 ? clampInt(rawWorkers, 1, 64, 0) : 0;
    const matched = resolveAssignment(s, opts);
    const template = (matched && matched.message) || s.customMessage;
    if (template) {
      return applyPlaceholders(template, s.windowHours, span, workers);
    }
    if (workers > 0) {
      return applyPlaceholders(DEFAULT_WORKERS_MESSAGE_TEMPLATE, s.windowHours, span, workers);
    }
    return applyPlaceholders(DEFAULT_MESSAGE_TEMPLATE, s.windowHours, span, workers);
  }

  function due(settings, lastAt, now) {
    const s = sanitize(settings);
    if (!s.enabled) return false;
    const t = Number(now);
    const last = Number(lastAt);
    if (!Number.isFinite(t)) return false;
    if (!Number.isFinite(last) || last <= 0) return false;
    return t - last >= s.everyMin * 60 * 1000;
  }

  function fromStorage(raw) {
    const r = raw || {};
    return sanitize({
      enabled: r[KEYS.enabled],
      everyMin: r[KEYS.everyMin],
      windowHours: r[KEYS.windowHours],
      customMessage: r[KEYS.customMessage],
      assignments: r[KEYS.assignments],
    });
  }

  function toStorage(settings) {
    const s = sanitize(settings);
    return {
      [KEYS.enabled]: s.enabled,
      [KEYS.everyMin]: s.everyMin,
      [KEYS.windowHours]: s.windowHours,
      [KEYS.customMessage]: s.customMessage,
      [KEYS.assignments]: s.assignments,
    };
  }

  function sanitizeLastAtMap(raw) {
    const out = {};
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return out;
    const entries = Object.entries(raw)
      .map(([k, v]) => [normalizeTargetKey(k), Number(v)])
      .filter(([k, v]) => k && !UNSAFE_KEYS.has(k) && Number.isFinite(v) && v > 0)
      .sort((a, b) => b[1] - a[1])
      .slice(0, LIMITS.maxLastAtKeys);
    for (const [k, v] of entries) out[k] = v;
    return out;
  }

  function sanitizeCount(raw) {
    const n = Number(raw);
    return Number.isFinite(n) && n > 0 ? Math.floor(n) : 0;
  }

  function sanitizeSentByKey(raw) {
    const out = {};
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return out;
    const entries = Object.entries(raw)
      .map(([k, v]) => [normalizeTargetKey(k), sanitizeCount(v)])
      .filter(([k, v]) => k && !UNSAFE_KEYS.has(k) && v > 0)
      .sort((a, b) => b[1] - a[1])
      .slice(0, LIMITS.maxSentByKey);
    for (const [k, v] of entries) out[k] = v;
    return out;
  }

  function incrementSentMap(raw, pk) {
    const clean = sanitizeSentByKey(raw);
    if (!pk || UNSAFE_KEYS.has(pk)) return clean;
    const nextVal = (hasOwn(clean, pk) ? clean[pk] : 0) + 1;
    if (!hasOwn(clean, pk) && Object.keys(clean).length >= LIMITS.maxSentByKey) {
      const drop = Object.entries(clean).sort((a, b) => a[1] - b[1])[0];
      if (drop) delete clean[drop[0]];
    }
    clean[pk] = nextVal;
    return clean;
  }

  // Editors re-render line breaks as other whitespace and add zero-width characters.
  function pendingTextKey(text) {
    return String(text || '').replace(/[\u200b-\u200d\u2060]/g, '').replace(/\s+/g, ' ').trim();
  }

  function livePending(entry, now) {
    const age = entry ? now - entry.at : -1;
    return age >= 0 && age <= PENDING_TTL_MS;
  }

  // { [pageKey]: { text, at, attempts } }: live entries only, newest first.
  function sanitizePending(raw, now) {
    const out = {};
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return out;
    const entries = Object.entries(raw)
      .filter(([k, v]) => k && !UNSAFE_KEYS.has(k) && v && typeof v.text === 'string' && pendingTextKey(v.text))
      .map(([k, v]) => [k, { text: v.text, at: Number(v.at), attempts: Math.max(1, sanitizeCount(v.attempts)) }])
      .filter(([, v]) => livePending(v, now))
      .sort((a, b) => b[1].at - a[1].at)
      .slice(0, LIMITS.maxPendingSends);
    for (const [k, v] of entries) out[k] = v;
    return out;
  }

  const DEFAULT_COMPOSER_SELECTORS = ['div[contenteditable="true"]', 'textarea'];
  const DEFAULT_SEND_SELECTORS = ['button[aria-label*="Send" i]', 'button[type="submit"]'];

  function visible(el) {
    if (!el || !el.isConnected) return false;
    if (el.disabled || el.getAttribute('aria-disabled') === 'true' || el.getAttribute('aria-hidden') === 'true') return false;
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return false;
    const s = getComputedStyle(el);
    return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
  }
  function allRoots(root) {
    const roots = [root];
    for (const el of root.querySelectorAll('*')) if (el.shadowRoot) roots.push(...allRoots(el.shadowRoot));
    return roots;
  }
  function firstVisible(selectors) {
    for (const sel of selectors || []) {
      for (const r of allRoots(document)) {
        for (const el of r.querySelectorAll(sel)) {
          if (visible(el)) return el;
        }
      }
    }
    return null;
  }
  function placeCaretAtEnd(el) {
    try {
      if (typeof window === 'undefined' || typeof window.getSelection !== 'function' || typeof document.createRange !== 'function') return;
      const sel = window.getSelection();
      if (!sel || typeof sel.removeAllRanges !== 'function' || typeof sel.addRange !== 'function') return;
      const range = document.createRange();
      range.selectNodeContents(el);
      range.collapse(false);
      sel.removeAllRanges();
      sel.addRange(range);
    } catch (_) {}
  }
  function dispatchComposerEvent(el, type, Ctor, init) {
    try {
      const evt = typeof Ctor === 'function' ? new Ctor(type, init) : { type, ...(init || {}) };
      el.dispatchEvent(evt);
    } catch (_) {
      try { el.dispatchEvent({ type, ...(init || {}) }); } catch (__) {}
    }
  }
  function setComposerText(el, text) {
    el.focus();
    const isField = el.tagName === 'TEXTAREA' || el.tagName === 'INPUT';
    const expected = String(text || '').replace(/\s+/g, ' ').trim();
    // Prefer a real edit command: React/ProseMirror chat composers only enable Send for
    // real text insertion (execCommand), not for a plain value/textContent write.
    try {
      if (isField) {
        const prev = el.value;
        if (typeof document.execCommand === 'function') {
          el.select && el.select();
          if (document.execCommand('insertText', false, text)) {
            if (el.value !== prev || el.value === text) {
              el.dispatchEvent(new Event('input', { bubbles: true }));
              el.dispatchEvent(new Event('change', { bubbles: true }));
              return;
            }
          }
        }
      } else {
        placeCaretAtEnd(el);
        if (typeof document.execCommand === 'function') {
          if (document.execCommand('insertText', false, text)) {
            const after = composerText(el);
            if (after.length > 0 && (!expected || after.includes(expected))) return;
          }
        }
      }
    } catch (_) { /* fall back to direct write below */ }
    if (isField) {
      const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      const desc = Object.getOwnPropertyDescriptor(proto, 'value');
      if (desc && desc.set) desc.set.call(el, text); else el.value = text;
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
      return;
    }
    const p = el.querySelector && el.querySelector('p');
    if (p) p.textContent = text;
    else el.textContent = text;
    const inputCtor = typeof InputEvent === 'function' ? InputEvent : (typeof Event === 'function' ? Event : null);
    const eventCtor = typeof Event === 'function' ? Event : null;
    dispatchComposerEvent(el, 'beforeinput', inputCtor, { bubbles: true, cancelable: true, inputType: 'insertText', data: text });
    dispatchComposerEvent(el, 'input', inputCtor, { bubbles: true, inputType: 'insertText', data: text });
    dispatchComposerEvent(el, 'change', eventCtor, { bubbles: true });
  }
  // Find the chat composer, type the nudge text into it, and send it.
  // Returns { ok, method, reason }.
  function composerText(el) {
    return String(el && (el.tagName === 'TEXTAREA' ? el.value : (el.innerText || el.textContent)) || '').replace(/\s+/g, ' ').trim();
  }
  function pressEnter(el) {
    for (const type of ['keydown', 'keypress', 'keyup']) {
      const evt = {
        type, key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true,
        preventDefault() {}, stopPropagation() {},
      };
      const dispatched = typeof KeyboardEvent === 'function' ? new KeyboardEvent(type, evt) : evt;
      el.dispatchEvent(dispatched);
    }
  }
  // Send button may stay disabled for a moment after the composer is filled (ChatGPT enables
  // it on a later render tick). Poll briefly before falling back to an Enter keypress.
  function whenSendEnabled(options, timeoutMs) {
    return new Promise((resolve) => {
      const deadline = Date.now() + (timeoutMs || 3500);
      const probe = () => {
        const btn = firstVisible(options.sendButtonSelectors || DEFAULT_SEND_SELECTORS);
        if (btn && !btn.disabled && btn.getAttribute('aria-disabled') !== 'true') return resolve(btn);
        if (Date.now() >= deadline) return resolve(null);
        setTimeout(probe, 100);
      };
      probe();
    });
  }
  // Resolve true when the composer is empty (the send was submitted and the site cleared
  // the input), false if text is still sitting there after the timeout.
  function whenComposerEmpty(el, timeoutMs) {
    return new Promise((resolve) => {
      const deadline = Date.now() + (timeoutMs || 3000);
      const probe = () => {
        if (!composerText(el)) return resolve(true);
        if (Date.now() >= deadline) return resolve(false);
        setTimeout(probe, 100);
      };
      probe();
    });
  }
  function dispatchMousePress(el) {
    for (const [type, buttons] of [['mousedown', 1], ['mouseup', 0]]) {
      const init = { bubbles: true, cancelable: true, button: 0, buttons };
      const evt = typeof MouseEvent === 'function' ? new MouseEvent(type, init) : { type, ...init };
      el.dispatchEvent(evt);
    }
  }
  // Writes the composer and sends, then verifies the site actually accepted the message
  // (the composer clears). Returns { ok, method?, reason?, recovered? }.
  // options.pending (scheduled nudges and Send now) lets a leftover own nudge be submitted once:
  //   owns(text): true if the text is ours
  //   claim(text): null if the text is not ours, else { ok } once the attempt is saved
  //   save(text): remember the text we are about to write
  //   forget(): drop it when nothing was written
  //   active(): false once another chat is open or an automatic send is no longer wanted
  async function sendMessage(options, text) {
    const opts = options || {};
    const pending = opts.pending || null;
    if (typeof document === 'undefined') return { ok: false, reason: 'no document' };
    const composer = firstVisible(opts.composerSelectors || DEFAULT_COMPOSER_SELECTORS);
    if (!composer) return { ok: false, reason: 'no composer' };
    const leftover = composerText(composer);
    if (leftover) {
      // Never overwrite or send an unsent draft the user is typing.
      const draft = { ok: false, reason: 'composer draft' };
      if (!pending || !pending.owns(leftover)) return draft;
      const unchanged = () => composer.isConnected && pending.active() && composerText(composer) === leftover;
      // Wait for the button first, so the one attempt is only used when we are about to press.
      const button = await whenSendEnabled(opts, 3500);
      if (!unchanged()) return draft;
      if (typeof opts.beforeSubmit === 'function') {
        const gate = await opts.beforeSubmit({ composer, button, recovery: true });
        if (!gate || gate.allow !== true) {
          await pending.forget();
          return { ok: false, reason: (gate && gate.reason) || 'unknown', recovered: true };
        }
        if (!unchanged()) return draft;
      }
      const claimed = await pending.claim(leftover);
      if (!claimed) return draft;
      if (!claimed.ok) return { ok: false, reason: 'stuck composer' };
      const result = await submitComposer(composer, button, opts, unchanged);
      return { ...result, recovered: true };
    }
    if (pending) {
      await pending.save(text);
      // Saving takes a moment: the user may have typed or opened another chat meanwhile.
      const typed = !!composerText(composer);
      if (typed || !composer.isConnected || !pending.active()) {
        await pending.forget();
        return { ok: false, reason: typed ? 'composer draft' : 'chat changed' };
      }
    }
    try { setComposerText(composer, text); } catch (e) { return { ok: false, reason: 'composer write failed' }; }
    const expectedText = composerText(composer);
    // The Send button may be disabled for a tick after the input event.
    const button = await whenSendEnabled(opts, 3500);
    if (typeof opts.beforeSubmit === 'function') {
      const gate = await opts.beforeSubmit({ composer, button, recovery: false });
      if (!gate || gate.allow !== true) {
        if (pending) await pending.forget();
        return { ok: false, reason: (gate && gate.reason) || 'unknown' };
      }
    }
    const stillActive = () => (!pending || (composer.isConnected && pending.active())) && composerText(composer) === expectedText;
    return submitComposer(composer, button, opts, stillActive);
  }

  // Submit what is in the composer, Send button first. Recovery passes mayPress, checked right
  // before every press, because the user can type or change chats while we wait.
  async function submitComposer(composer, button, opts, mayPress) {
    const changed = { ok: false, reason: 'composer draft' };
    if (!mayPress()) return changed;
    if (button) {
      try { button.click(); } catch (e) { /* fall through */ }
      if (await whenComposerEmpty(composer, 3000)) return { ok: true, method: 'button' };
      if (!mayPress()) return changed;
      if (opts.sendOnMouseDown && typeof button.dispatchEvent === 'function') {
        if (typeof opts.beforeSubmit === 'function') {
          const gate = await opts.beforeSubmit({ composer, button, recovery: false });
          if (!gate || gate.allow !== true) {
            if (opts.pending) await opts.pending.forget();
            return { ok: false, reason: (gate && gate.reason) || 'unknown' };
          }
          if (!mayPress()) return changed;
        }
        let pressed = false;
        try { dispatchMousePress(button); pressed = true; } catch (e) { /* fall through to Enter */ }
        if (pressed && await whenComposerEmpty(composer, 1500)) return { ok: true, method: 'button' };
        if (!mayPress()) return changed;
      }
    }
    // Fallback: press Enter, then verify again.
    if (typeof opts.beforeSubmit === 'function') {
      const gate = await opts.beforeSubmit({ composer, button, recovery: false });
      if (!gate || gate.allow !== true) {
        if (opts.pending) await opts.pending.forget();
        return { ok: false, reason: (gate && gate.reason) || 'unknown' };
      }
      if (!mayPress()) return changed;
    }
    try { pressEnter(composer); } catch (e) { return { ok: false, reason: 'send failed' }; }
    if (await whenComposerEmpty(composer, 3000)) return { ok: true, method: 'enter' };
    return { ok: false, reason: 'send not confirmed' };
  }

  // Content-script mount. options: { marker, composerSelectors, sendButtonSelectors, workers }
  function attachContentScript(options) {
    const opts = options || {};
    const hasChrome = typeof chrome !== 'undefined' && chrome.storage;
    if (!hasChrome) return null;
    const store = chrome.storage;
    let settings = sanitize(DEFAULTS);
    let lastAt = 0;
    let lastAtByKey = {};
    let pendingByKey = {};
    let sending = false;
    let emptySeen = null; // { pk, sent, at, gone }: this tab's composer is empty for that fingerprint
    let heldAt = 0; // `at` of the last leftover seen in this tab's composer
    let loaded = false;
    let timer = null;
    let warnedContext = false;

    // Extension reloads can leave the old isolated-world timer alive. Warn once; do not
    // change the existing scheduler or send policy without explicit operator approval.
    function warnStaleContext() {
      if (warnedContext) return;
      try { if (chrome.runtime?.id) return; } catch (_) {}
      warnedContext = true;
      console.warn('[NudgeMode] Extension context invalidated; reload this tab to restore the extension connection.');
    }

    function currentContext() {
      const rawUrl = (typeof window !== 'undefined' && window.location && typeof window.location.href === 'string')
        ? window.location.href
        : (typeof opts.url === 'string' ? opts.url : '');
      const url = opts.matchByTitleOnly ? '' : rawUrl;
      const title = (opts.matchByTitleOnly && typeof opts.getTitle === 'function')
        ? String(opts.getTitle() || '')
        : ((typeof opts.getTitle === 'function' ? String(opts.getTitle() || '') : '')
          || ((typeof document !== 'undefined' && typeof document.title === 'string') ? document.title : '')
          || (typeof opts.title === 'string' ? opts.title : ''));
      return { ...opts, url, title };
    }

    function activePageKey(ctx) {
      if (typeof opts.getTargetKey === 'function') {
        const customKey = normalizeTargetKey(opts.getTargetKey(ctx));
        if (customKey) return customKey;
      }
      return pageKey(ctx && ctx.url);
    }

    function readLastAt(pk) {
      if (pk) return (hasOwn(lastAtByKey, pk) ? Number(lastAtByKey[pk]) : 0) || 0;
      return lastAt;
    }

    function writeLastAt(pk, ts) {
      lastAt = ts;
      const patch = { [KEYS.lastAt]: ts };
      if (pk && !UNSAFE_KEYS.has(pk)) {
        lastAtByKey = sanitizeLastAtMap({ ...lastAtByKey, [pk]: ts });
        patch[KEYS.lastAtByKey] = lastAtByKey;
      }
      try { return Promise.resolve(store.local.set(patch)).catch(() => {}); } catch (_) { return Promise.resolve(); }
    }

    function recordSent(pk) {
      return Promise.resolve(store.local.get({ [KEYS.sentCount]: 0, [KEYS.sentByKey]: {} }))
        .then((raw) => {
          const nextCount = sanitizeCount(raw && raw[KEYS.sentCount]) + 1;
          const patch = { [KEYS.sentCount]: nextCount };
          if (pk && !UNSAFE_KEYS.has(pk)) {
            patch[KEYS.sentByKey] = incrementSentMap(raw && raw[KEYS.sentByKey], pk);
          }
          try { store.local.set(patch); } catch (_) {}
          return nextCount;
        })
        .catch(() => null);
    }

    // Re-read storage before every change, one tab at a time: another tab may have used the attempt.
    function updatePending(change) {
      const locks = typeof navigator !== 'undefined' && navigator.locks;
      return locks ? locks.request(KEYS.pendingSend, () => changePending(change)) : changePending(change);
    }

    async function changePending(change) {
      const raw = await store.local.get({ [KEYS.pendingSend]: {} });
      const map = sanitizePending(raw && raw[KEYS.pendingSend], Date.now());
      const result = change(map);
      if (result === null) return null;
      const next = sanitizePending(map, Date.now());
      await store.local.set({ [KEYS.pendingSend]: next });
      pendingByKey = next;
      return result;
    }

    function livePendingFor(pk) {
      const entry = pk && hasOwn(pendingByKey, pk) ? pendingByKey[pk] : null;
      return livePending(entry, Date.now()) ? entry : null;
    }

    // Still this tab's leftover. Other tabs share the fingerprint, so an empty composer here says
    // nothing about theirs: remember it locally and leave the stored entry alone.
    function goneHere(pk, entry) {
      return !!(emptySeen && emptySeen.gone && emptySeen.pk === pk && emptySeen.sent === entry.at);
    }

    function matchesPending(entry, text) {
      const key = pendingTextKey(text);
      return !!(entry && key && key === pendingTextKey(entry.text));
    }

    // True when text is this chat's own unsent nudge, so callers need not treat it as a human
    // draft. False while a send is in flight, because that text is still being submitted.
    function isOwnLeftover(text) {
      return !sending && ownsText(activePageKey(currentContext()), text);
    }

    function ownsText(pk, text) {
      const entry = livePendingFor(pk);
      return matchesPending(entry, text) && !goneHere(pk, entry);
    }

    async function forgetPending(pk) {
      if (!pk || !hasOwn(pendingByKey, pk)) return;
      try { await updatePending((map) => { delete map[pk]; }); } catch (_) {}
    }

    // Look at the open chat's fingerprint: true when its leftover should be submitted now, with a
    // Send button ready to take it. Once the composer has stayed empty the leftover is gone, so
    // the same words later are a human's.
    function recoveryDue(ctx, pk) {
      const entry = livePendingFor(pk);
      const composer = entry && firstVisible(ctx.composerSelectors || DEFAULT_COMPOSER_SELECTORS);
      if (emptySeen && !emptySeen.gone && !composer) emptySeen = null;
      if (!composer || goneHere(pk, entry)) return false;
      const now = Date.now();
      if (!composerText(composer)) {
        if (!emptySeen || emptySeen.pk !== pk || emptySeen.sent !== entry.at) emptySeen = { pk, sent: entry.at, at: now, gone: false };
        else if (now - emptySeen.at >= EMPTY_SETTLE_MS) {
          emptySeen.gone = true;
          if (heldAt === entry.at) forgetPending(pk); // the leftover was in this tab, so no other tab needs it
        }
        return false;
      }
      emptySeen = null;
      if (!matchesPending(entry, composerText(composer))) return false;
      heldAt = entry.at;
      return settings.enabled && entry.attempts === 1 && now - entry.at >= RECOVERY_DELAY_MS
        && !!firstVisible(ctx.sendButtonSelectors || DEFAULT_SEND_SELECTORS);
    }

    // Our leftover still has its attempt: a due nudge waits for recoveryDue rather than spend it early.
    function recoveryWaiting(ctx, pk) {
      const entry = livePendingFor(pk);
      const composer = entry && entry.attempts === 1 && firstVisible(ctx.composerSelectors || DEFAULT_COMPOSER_SELECTORS);
      return !!composer && ownsText(pk, composerText(composer));
    }

    async function runCreditCheck(automatic, ctx, pk) {
      if (typeof opts.checkCredit !== 'function') return { allow: true, reason: 'available' };
      try {
        const res = await opts.checkCredit({ automatic: automatic !== false, enabled: !!settings.enabled, ctx, pk });
        if (res && res.allow === true) return { allow: true, reason: res.reason || 'available' };
        return { allow: false, reason: (res && typeof res.reason === 'string' && res.reason) || 'unknown' };
      } catch (_) {
        return { allow: false, reason: 'unknown' };
      }
    }

    function withSendLock(pk, fn) {
      if (typeof opts.checkCredit !== 'function') return fn();
      const locks = typeof navigator !== 'undefined' && navigator.locks;
      return locks ? locks.request('nudge-send:' + (pk || 'default'), fn) : fn();
    }

    // One nudge for this chat: send the text, or submit our own leftover instead.
    async function sendNudge(ctx, pk, text, automatic) {
      warnStaleContext();
      if (sending) return { ok: false, reason: 'send in progress' };
      sending = true;
      try {
        return await withSendLock(pk, async () => {
          const isAuto = automatic !== false;
          if (isAuto && !settings.enabled) return { ok: false, reason: 'paused' };
          if (isAuto && pk && typeof opts.checkCredit === 'function') {
            try {
              const rawLocal = await store.local.get({ [KEYS.lastAt]: 0, [KEYS.lastAtByKey]: {} });
              const freshMap = sanitizeLastAtMap(rawLocal && rawLocal[KEYS.lastAtByKey]);
              const freshLast = (hasOwn(freshMap, pk) ? Number(freshMap[pk]) : 0) || 0;
              if (freshLast > 0) lastAtByKey = freshMap;
              if (!due(settings, freshLast || readLastAt(pk), Date.now()) && !recoveryDue(currentContext(), pk)) {
                return { ok: false, reason: 'not due' };
              }
            } catch (_) {}
          }
          if (typeof document !== 'undefined') {
            const preComposer = firstVisible(ctx.composerSelectors || DEFAULT_COMPOSER_SELECTORS);
            const preLeftover = preComposer ? composerText(preComposer) : '';
            if (preLeftover && !ownsText(pk, preLeftover)) {
              if (isAuto && typeof opts.checkCredit === 'function') await writeLastAt(pk, Date.now());
              return { ok: false, reason: 'composer draft' };
            }
          }
          const preCheck = await runCreditCheck(isAuto, currentContext(), pk);
          if (!preCheck.allow) {
            if (preCheck.reason !== 'paused') {
              await forgetPending(pk);
              if (isAuto && typeof opts.checkCredit === 'function') await writeLastAt(pk, Date.now());
            }
            return { ok: false, reason: preCheck.reason };
          }
          const curAfterPre = currentContext();
          if (activePageKey(curAfterPre) !== pk || !urlAllowed(curAfterPre)) {
            return { ok: false, reason: 'chat changed' };
          }
          if (isAuto && !settings.enabled) return { ok: false, reason: 'paused' };
        const pending = {
          owns: (leftover) => ownsText(pk, leftover),
          claim: async (leftover) => {
            let own = false;
            try {
              return await updatePending((map) => {
                const entry = pk && hasOwn(map, pk) ? map[pk] : null;
                own = matchesPending(entry, leftover);
                if (!own) return null;
                if (entry.attempts > 1) return { ok: false };
                entry.attempts++;
                return { ok: true };
              });
            } catch (_) { return own ? { ok: false } : null; }
          },
          save: async (value) => {
            if (!pk || UNSAFE_KEYS.has(pk)) return;
            try { await updatePending((map) => { map[pk] = { text: value, at: Date.now(), attempts: 1 }; }); } catch (_) {}
          },
          forget: () => forgetPending(pk),
          active: () => {
            const c = currentContext();
            return activePageKey(c) === pk && urlAllowed(c) && (!isAuto || settings.enabled);
          },
        };
        const beforeSubmit = async () => {
          const c = currentContext();
          if (activePageKey(c) !== pk || !urlAllowed(c)) return { allow: false, reason: 'chat changed' };
          if (isAuto && !settings.enabled) return { allow: false, reason: 'paused' };
          return runCreditCheck(isAuto, c, pk);
        };
        const result = await sendMessage({ ...ctx, pending, beforeSubmit }, text);
        if (result.ok) {
          await forgetPending(pk);
          await recordSent(pk);
          await writeLastAt(pk, Date.now());
        } else if (typeof opts.checkCredit === 'function' && result.reason !== 'paused' && result.reason !== 'composer draft' && result.reason !== 'send not confirmed') {
          await forgetPending(pk);
          if (isAuto) await writeLastAt(pk, Date.now());
        }
        const left = livePendingFor(pk);
        if (left && !result.ok && result.reason === 'send not confirmed') heldAt = left.at;
        return result;
        });
      } finally { sending = false; }
    }

    function urlAllowed(ctx) {
      if (typeof opts.isAllowedUrl !== 'function') return true;
      return !!opts.isAllowedUrl(ctx && ctx.url);
    }

    function check() {
      warnStaleContext();
      if (!loaded || sending) return;
      const ctx = currentContext();
      const pk = activePageKey(ctx);
      if (emptySeen && !emptySeen.gone && emptySeen.pk !== pk) emptySeen = null; // left the chat
      if (!urlAllowed(ctx)) return;
      if (opts.requireAssignment && !resolveAssignment(settings, { ...ctx, targetKey: pk })) return;
      const currentLast = readLastAt(pk);
      if (!currentLast) {
        // First run for this assistant/page: start the clock now instead of firing immediately.
        writeLastAt(pk, Date.now());
        return;
      }
      if (recoveryDue(ctx, pk)) {
        // A recovered nudge is this interval's nudge (sendNudge persists lastAt on ok).
        sendNudge(ctx, pk, livePendingFor(pk).text, true).catch(() => {});
      } else if (due(settings, currentLast, Date.now())) {
        if (typeof opts.checkCredit !== 'function') writeLastAt(pk, Date.now());
        if (recoveryWaiting(ctx, pk)) return; // the leftover is this interval's nudge
        // No visible toast: the sent message itself (in the chat) is the feedback.
        sendNudge(ctx, pk, message(settings, { ...ctx, targetKey: pk }), true).catch(() => {});
      }
    }

    Promise.all([
      store[STORAGE_AREA].get(storageDefaults()),
      store.local.get({ [KEYS.lastAt]: 0, [KEYS.lastAtByKey]: {}, [KEYS.pendingSend]: {} }),
    ]).then(([rawSettings, rawLocal]) => {
      settings = fromStorage(rawSettings);
      lastAt = Number(rawLocal && rawLocal[KEYS.lastAt]) || 0;
      lastAtByKey = sanitizeLastAtMap(rawLocal && rawLocal[KEYS.lastAtByKey]);
      pendingByKey = sanitizePending(rawLocal && rawLocal[KEYS.pendingSend], Date.now());
      loaded = true;
      check();
    }).catch(() => { loaded = true; });
    if (store.onChanged && store.onChanged.addListener) {
      store.onChanged.addListener((ch, area) => {
        if (area === STORAGE_AREA && (ch[KEYS.enabled] || ch[KEYS.everyMin] || ch[KEYS.windowHours] || ch[KEYS.customMessage] || ch[KEYS.assignments])) {
          const wasEnabled = settings.enabled;
          const next = { ...settings };
          if (ch[KEYS.enabled]) next.enabled = ch[KEYS.enabled].newValue;
          if (ch[KEYS.everyMin]) next.everyMin = ch[KEYS.everyMin].newValue;
          if (ch[KEYS.windowHours]) next.windowHours = ch[KEYS.windowHours].newValue;
          if (ch[KEYS.customMessage]) next.customMessage = ch[KEYS.customMessage].newValue;
          if (ch[KEYS.assignments]) next.assignments = ch[KEYS.assignments].newValue;
          settings = sanitize(next);
          // Re-enabling starts a fresh interval instead of firing right away.
          if (loaded && !wasEnabled && settings.enabled) {
            writeLastAt(activePageKey(currentContext()), Date.now());
          }
          check();
        }
        if (area === 'local') {
          if (ch[KEYS.lastAt]) lastAt = Number(ch[KEYS.lastAt].newValue) || 0;
          if (ch[KEYS.lastAtByKey]) lastAtByKey = sanitizeLastAtMap(ch[KEYS.lastAtByKey].newValue);
          if (ch[KEYS.pendingSend]) pendingByKey = sanitizePending(ch[KEYS.pendingSend].newValue, Date.now());
        }
      });
    }
    timer = setInterval(check, CHECK_MS);
    // Popup "Send now": run one nudge immediately, regardless of the interval, and report the result.
    let onMessage = null;
    if (typeof chrome !== 'undefined' && chrome.runtime && chrome.runtime.onMessage) {
      onMessage = (msg, sender, sendResponse) => {
        if (!msg || msg.type !== SEND_NOW_TYPE) return undefined;
        const ctx = currentContext();
        if (!urlAllowed(ctx)) {
          sendResponse({ ok: false, reason: 'page URL out of scope' });
          return true;
        }
        const patch = { ...settings };
        if (typeof msg.customMessage === 'string') patch.customMessage = msg.customMessage;
        if (msg.assignments && typeof msg.assignments === 'object' && !Array.isArray(msg.assignments)) {
          patch.assignments = msg.assignments;
        }
        settings = sanitize(patch);
        const pk = activePageKey(ctx);
        if (opts.requireAssignment && !resolveAssignment(settings, { ...ctx, targetKey: pk })) {
          sendResponse({ ok: false, reason: 'no matching assignment for active chat' });
          return true;
        }
        sendNudge(ctx, pk, message(settings, { ...ctx, targetKey: pk }), false).then((result) => {
          sendResponse({ ok: result.ok, method: result.method || null, reason: result.reason || null, recovered: !!result.recovered });
        }).catch(() => sendResponse({ ok: false, reason: 'send failed' }));
        return true;
      };
      try { chrome.runtime.onMessage.addListener(onMessage); } catch (_) {}
    }
    const stop = () => {
      if (timer) { clearInterval(timer); timer = null; }
      if (onMessage) { try { chrome.runtime.onMessage.removeListener(onMessage); } catch (_) {} onMessage = null; }
    };
    return { stop, check, isOwnLeftover };
  }

  // Popup controls: #nudgeEnabled, #nudgeEveryMin, #nudgeWindowHours, #nudgeCustomMessage,
  // plus per-assistant assignment controls (#nudgeAssignmentKey, #nudgeAssignmentMessage,
  // #nudgeAssignmentSave, #nudgeAssignmentClear, #nudgeAssignmentStatus, #nudgeAssignmentList,
  // #nudgeAssignmentsJson, #nudgeAssignmentsImport, #nudgeAssignmentsExport). No-op if absent.
  function attachPopup(options) {
    const opts = options || {};
    if (typeof document === 'undefined' || typeof chrome === 'undefined' || !chrome.storage) return;
    const $ = (id) => document.getElementById(id);
    const enabled = $('nudgeEnabled');
    if (!enabled) return;
    const every = $('nudgeEveryMin');
    const hours = $('nudgeWindowHours');
    const custom = $('nudgeCustomMessage');
    const assignKey = $('nudgeAssignmentKey');
    const assignMsg = $('nudgeAssignmentMessage');
    const assignSave = $('nudgeAssignmentSave');
    const assignClear = $('nudgeAssignmentClear');
    const assignStatus = $('nudgeAssignmentStatus');
    const assignList = $('nudgeAssignmentList');
    const assignJson = $('nudgeAssignmentsJson');
    const assignImport = $('nudgeAssignmentsImport');
    const assignExport = $('nudgeAssignmentsExport');
    const sentCountEl = $('nudgeSentCount');

    let state = sanitize(DEFAULTS);
    let loaded = false;
    let customDirty = false;
    let assignDirty = false;
    let sentCount = 0;
    let sentByKey = {};
    let activeTab = { url: '', title: '' };
    let keyTouched = false;
    let customTimer = null;
    let assignTimer = null;

    const setAssignStatus = (text) => { if (assignStatus) assignStatus.textContent = text; };

    function activeSentKey() {
      if (!opts.skipUrlPrefill) return pageKey(activeTab.url);
      const raw = normalizeTargetKey((assignKey && assignKey.value) || '');
      if (!raw) return '';
      if (hasOwn(sentByKey, raw)) return raw;
      for (const prefix of ['whatsapp:', 'telegram:']) {
        const prefixed = normalizeTargetKey(prefix + raw);
        if (prefixed && hasOwn(sentByKey, prefixed)) return prefixed;
      }
      return '';
    }

    function renderSentCount() {
      if (!sentCountEl) return;
      const k = activeSentKey();
      const here = (k && hasOwn(sentByKey, k)) ? sentByKey[k] : 0;
      sentCountEl.textContent = here > 0
        ? 'Nudges sent: ' + sentCount + ' (' + here + ' here)'
        : 'Nudges sent: ' + sentCount;
    }

    function loadSentCount() {
      if (!sentCountEl || !chrome.storage.local || !chrome.storage.local.get) return;
      chrome.storage.local.get({ [KEYS.sentCount]: 0, [KEYS.sentByKey]: {} }, (raw) => {
        sentCount = sanitizeCount(raw && raw[KEYS.sentCount]);
        sentByKey = sanitizeSentByKey(raw && raw[KEYS.sentByKey]);
        renderSentCount();
      });
    }

    function renderAssignmentList() {
      if (!assignList || typeof document.createElement !== 'function') return;
      assignList.textContent = '';
      const entries = Object.entries(state.assignments);
      if (!entries.length) {
        assignList.textContent = 'No per-assistant assignments saved.';
        return;
      }
      const header = document.createElement('div');
      header.textContent = 'Saved assignments (' + entries.length + '):';
      assignList.appendChild(header);
      for (const [key, msg] of entries) {
        const row = document.createElement('div');
        row.style.cssText = 'display:flex;align-items:center;gap:4px;margin-top:2px';
        const pick = document.createElement('button');
        pick.type = 'button';
        pick.textContent = key.length > 36 ? '...' + key.slice(-33) : key;
        pick.title = key + '\n' + msg;
        pick.style.cssText = 'flex:1;text-align:left;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11px;padding:2px 4px';
        pick.addEventListener('click', () => {
          if (assignTimer) { clearTimeout(assignTimer); assignTimer = null; saveAssignment(false); }
          keyTouched = true;
          if (assignKey) assignKey.value = key;
          if (assignMsg) assignMsg.value = msg;
          setAssignStatus('Editing ' + key);
          renderSentCount();
        });
        const del = document.createElement('button');
        del.type = 'button';
        del.textContent = '×';
        del.title = 'Remove assignment for ' + key;
        del.style.cssText = 'font-size:11px;padding:2px 6px';
        del.addEventListener('click', () => removeAssignment(key));
        row.appendChild(pick);
        row.appendChild(del);
        assignList.appendChild(row);
      }
    }

    function syncAssignmentFieldsFromState() {
      if (!assignKey || !assignMsg) return;
      if (!keyTouched) {
        const lookupCtx = opts.skipUrlPrefill ? { url: '', title: activeTab.title } : activeTab;
        const matched = resolveAssignment(state, lookupCtx);
        const suggested = (matched && matched.key) || (opts.skipUrlPrefill ? '' : pageKey(activeTab.url)) || '';
        if (suggested && assignKey.value !== suggested) assignKey.value = suggested;
      }
      const k = normalizeTargetKey(assignKey.value);
      const saved = (k && hasOwn(state.assignments, k) && state.assignments[k]) || '';
      if (assignMsg.value !== saved) assignMsg.value = saved;
      renderSentCount();
    }

    function render(s) {
      state = sanitize(s);
      enabled.checked = !!state.enabled;
      if (every) every.value = String(state.everyMin);
      if (hours) hours.value = String(state.windowHours);
      if (custom && custom.value !== state.customMessage) custom.value = state.customMessage;
      syncAssignmentFieldsFromState();
      renderAssignmentList();
    }

    const load = () => chrome.storage[STORAGE_AREA].get(storageDefaults(), (raw) => {
      loaded = true;
      render(fromStorage(raw));
    });
    load();
    loadSentCount();

    if (typeof chrome !== 'undefined' && chrome.tabs && chrome.tabs.query) {
      try {
        chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
          const tab = tabs && tabs[0];
          if (!tab) return;
          activeTab = { url: tab.url || '', title: tab.title || '' };
          syncAssignmentFieldsFromState();
          renderSentCount();
        });
      } catch (_) {}
    }

    enabled.addEventListener('change', () => chrome.storage[STORAGE_AREA].set({ [KEYS.enabled]: enabled.checked }));
    if (every) every.addEventListener('change', () => {
      const s = sanitize({ everyMin: Number(every.value) });
      every.value = String(s.everyMin);
      chrome.storage[STORAGE_AREA].set({ [KEYS.everyMin]: s.everyMin });
    });
    if (hours) hours.addEventListener('change', () => {
      const s = sanitize({ windowHours: Number(hours.value) });
      hours.value = String(s.windowHours);
      chrome.storage[STORAGE_AREA].set({ [KEYS.windowHours]: s.windowHours });
    });

    const saveCustom = () => {
      if (!custom) return;
      if (!loaded && !customDirty) return;
      const s = sanitize({ customMessage: custom.value });
      if (custom.value !== s.customMessage) custom.value = s.customMessage;
      const changed = s.customMessage !== state.customMessage;
      customDirty = false;
      if (!changed) return;
      state.customMessage = s.customMessage;
      chrome.storage[STORAGE_AREA].set({ [KEYS.customMessage]: s.customMessage });
    };
    if (custom) {
      custom.addEventListener('change', () => { customDirty = true; saveCustom(); });
      custom.addEventListener('blur', saveCustom);
      custom.addEventListener('input', () => {
        customDirty = true;
        if (customTimer) clearTimeout(customTimer);
        customTimer = setTimeout(() => { customTimer = null; saveCustom(); }, 250);
      });
    }

    function saveAssignment(explicit) {
      if (!assignKey || !assignMsg) return state.assignments;
      if (!explicit && !loaded && !assignDirty) return state.assignments;
      const key = normalizeTargetKey(assignKey.value);
      const val = String(assignMsg.value || '').trim().slice(0, LIMITS.customMessageMax);
      if (!key) {
        assignDirty = false;
        if (explicit) setAssignStatus('Enter an assistant URL, /path, or name first.');
        return state.assignments;
      }
      if (assignKey.value !== key) assignKey.value = key;
      const nextMap = { ...state.assignments };
      if (val) {
        nextMap[key] = val;
      } else {
        delete nextMap[key];
      }
      const sanitized = sanitizeAssignments(nextMap);
      if (val && !(key in sanitized)) {
        assignDirty = false;
        setAssignStatus('Could not save: sync storage limit (' + LIMITS.assignmentsJsonMaxBytes + ' B / ' + LIMITS.maxAssignments + ' entries).');
        return state.assignments;
      }
      const changed = JSON.stringify(sanitized) !== JSON.stringify(state.assignments);
      assignDirty = false;
      if (changed) {
        state.assignments = sanitized;
        chrome.storage[STORAGE_AREA].set({ [KEYS.assignments]: sanitized });
        renderAssignmentList();
      }
      if (explicit) setAssignStatus(val ? 'Saved for ' + key : 'Removed ' + key);
      return sanitized;
    }

    function removeAssignment(targetKey) {
      const key = normalizeTargetKey(targetKey || (assignKey && assignKey.value) || '');
      if (!key) return;
      const nextMap = { ...state.assignments };
      delete nextMap[key];
      state.assignments = sanitizeAssignments(nextMap);
      if (assignKey && normalizeTargetKey(assignKey.value) === key && assignMsg) assignMsg.value = '';
      chrome.storage[STORAGE_AREA].set({ [KEYS.assignments]: state.assignments });
      renderAssignmentList();
      setAssignStatus('Removed ' + key);
    }

    if (assignKey) {
      assignKey.addEventListener('input', () => {
        if (assignTimer) { clearTimeout(assignTimer); assignTimer = null; }
        keyTouched = true;
        renderSentCount();
      });
      assignKey.addEventListener('change', () => {
        if (assignTimer) { clearTimeout(assignTimer); assignTimer = null; }
        keyTouched = true;
        const k = normalizeTargetKey(assignKey.value);
        if (k) assignKey.value = k;
        if (assignMsg) assignMsg.value = (k && hasOwn(state.assignments, k) && state.assignments[k]) || '';
        renderSentCount();
      });
    }
    if (assignMsg) {
      assignMsg.addEventListener('change', () => { assignDirty = true; saveAssignment(false); });
      assignMsg.addEventListener('blur', () => saveAssignment(false));
      assignMsg.addEventListener('input', () => {
        assignDirty = true;
        if (assignTimer) clearTimeout(assignTimer);
        assignTimer = setTimeout(() => { assignTimer = null; saveAssignment(false); }, 250);
      });
    }
    if (assignSave) assignSave.addEventListener('click', () => saveAssignment(true));
    if (assignClear) assignClear.addEventListener('click', () => removeAssignment());

    if (assignExport && assignJson) {
      assignExport.addEventListener('click', () => {
        assignJson.value = JSON.stringify(state.assignments, null, 2);
        setAssignStatus('Loaded ' + Object.keys(state.assignments).length + ' assignment(s) as JSON.');
      });
    }
    if (assignImport && assignJson) {
      assignImport.addEventListener('click', () => {
        const raw = String(assignJson.value || '').trim();
        if (!raw) { setAssignStatus('Paste a JSON object of { "target": "message" } assignments.'); return; }
        let parsed;
        try { parsed = JSON.parse(raw); } catch (_) { setAssignStatus('Invalid JSON.'); return; }
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          setAssignStatus('JSON must be an object mapping target URL/name to message.');
          return;
        }
        const merged = { ...state.assignments };
        for (const [k, v] of Object.entries(parsed)) {
          const nk = normalizeTargetKey(k);
          if (!nk) continue;
          if (typeof v === 'string' && v.trim()) merged[nk] = v;
          else delete merged[nk];
        }
        const sanitized = sanitizeAssignments(merged);
        state.assignments = sanitized;
        chrome.storage[STORAGE_AREA].set({ [KEYS.assignments]: sanitized });
        syncAssignmentFieldsFromState();
        renderAssignmentList();
        setAssignStatus('Imported. ' + Object.keys(sanitized).length + ' assignment(s) saved.');
      });
    }

    chrome.storage.onChanged.addListener((ch, area) => {
      if (area === 'local') {
        let changed = false;
        if (ch[KEYS.sentCount]) { sentCount = sanitizeCount(ch[KEYS.sentCount].newValue); changed = true; }
        if (ch[KEYS.sentByKey]) { sentByKey = sanitizeSentByKey(ch[KEYS.sentByKey].newValue); changed = true; }
        if (changed) renderSentCount();
        return;
      }
      if (area !== STORAGE_AREA) return;
      if (ch[KEYS.enabled] || ch[KEYS.everyMin] || ch[KEYS.windowHours] || ch[KEYS.customMessage] || ch[KEYS.assignments]) load();
    });

    const sendNow = $('nudgeSendNow');
    const sendStatus = $('nudgeSendStatus');
    if (sendNow) {
      sendNow.addEventListener('click', () => {
        if (customTimer) { clearTimeout(customTimer); customTimer = null; }
        if (assignTimer) { clearTimeout(assignTimer); assignTimer = null; }
        const sendCustom = loaded || customDirty;
        const sendAssign = loaded || assignDirty;
        saveCustom();
        const currentAssignments = saveAssignment(false);
        const payload = { type: SEND_NOW_TYPE };
        if (custom && sendCustom) payload.customMessage = state.customMessage;
        if (assignKey && assignMsg && sendAssign) payload.assignments = currentAssignments || {};
        if (sendStatus) sendStatus.textContent = 'Sending...';
        const setStatus = (text) => { if (sendStatus) sendStatus.textContent = text; };
        if (typeof chrome === 'undefined' || !chrome.tabs || !chrome.tabs.query) { setStatus('No tab access.'); return; }
        chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
          const tab = tabs && tabs[0];
          if (!tab || tab.id === undefined) { setStatus('No active tab.'); return; }
          try {
            chrome.tabs.sendMessage(tab.id, payload, (res) => {
              const err = chrome.runtime && chrome.runtime.lastError;
              if (err) { setStatus('No nudge content script in this tab. Open the site and reload.'); return; }
              if (!res) { setStatus('No response from the page.'); return; }
              if (res.ok && res.recovered) setStatus('Sent the leftover nudge. Send again for the current message.');
              else if (res.ok) setStatus(res.method === 'button' ? 'Sent (Send button).' : 'Sent (Enter).');
              else setStatus('Not sent: ' + (res.reason || 'unknown'));
            });
          } catch (e) { setStatus('No nudge content script in this tab. Open the site and reload.'); }
        });
      });
    }
  }

  return {
    DEFAULTS,
    DEFAULT_MESSAGE_TEMPLATE,
    DEFAULT_WORKERS_MESSAGE_TEMPLATE,
    LIMITS,
    KEYS,
    STORAGE_AREA,
    SEND_NOW_TYPE,
    DEFAULT_COMPOSER_SELECTORS,
    DEFAULT_SEND_SELECTORS,
    normalizeTargetKey,
    pageKey,
    sanitizeAssignments,
    resolveAssignment,
    sanitize,
    message,
    due,
    fromStorage,
    toStorage,
    sendMessage,
    attachContentScript,
    attachPopup,
  };
})();

if (typeof globalThis !== 'undefined') globalThis.NudgeMode = NudgeMode;
if (typeof module !== 'undefined' && module.exports) module.exports = NudgeMode;
