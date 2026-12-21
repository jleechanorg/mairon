'use strict';

// Shared optional nudge mode for all auto-approve extensions.
// When enabled, once every N minutes (default 20) it types and sends a message into the
// page's chat composer: review the last H hours (default 4) of asks and keep working until
// the goals are truly complete.
// Classic script: exposes NudgeMode on globalThis and module.exports for node --test.
const NudgeMode = (() => {
  const DEFAULTS = { enabled: false, everyMin: 20, windowHours: 4, customMessage: '' };
  const LIMITS = { everyMinMin: 1, everyMinMax: 1440, windowHoursMin: 1, windowHoursMax: 24, customMessageMax: 2000 };
  const KEYS = {
    enabled: 'nudgeEnabled',
    everyMin: 'nudgeEveryMin',
    windowHours: 'nudgeWindowHours',
    customMessage: 'nudgeCustomMessage',
    lastAt: 'nudgeLastAt',
  };
  const STORAGE_AREA = 'sync';
  const CHECK_MS = 5000;
  const SEND_NOW_TYPE = 'nudge-now';

  function clampInt(value, min, max, fallback) {
    const n = Number(value);
    if (!Number.isFinite(n) || value === null || value === '') return fallback;
    return Math.min(max, Math.max(min, Math.round(n)));
  }

  function sanitize(raw) {
    const out = { ...DEFAULTS };
    if (!raw || typeof raw !== 'object') return out;
    if (typeof raw.enabled === 'boolean') out.enabled = raw.enabled;
    out.everyMin = clampInt(raw.everyMin, LIMITS.everyMinMin, LIMITS.everyMinMax, DEFAULTS.everyMin);
    out.windowHours = clampInt(raw.windowHours, LIMITS.windowHoursMin, LIMITS.windowHoursMax, DEFAULTS.windowHours);
    if (typeof raw.customMessage === 'string') out.customMessage = raw.customMessage.trim().slice(0, LIMITS.customMessageMax);
    return out;
  }

  function storageDefaults() {
    return toStorage(DEFAULTS);
  }

  function message(settings, options) {
    const s = sanitize(settings);
    const span = s.windowHours === 1 ? '1 hour' : s.windowHours + ' hours';
    const opts = options || {};
    const rawWorkers = Number(opts.workers);
    const workers = Number.isFinite(rawWorkers) && rawWorkers > 0 ? clampInt(rawWorkers, 1, 64, 0) : 0;
    if (s.customMessage) {
      return s.customMessage
        .replace(/\{hours\}/g, String(s.windowHours))
        .replace(/\{span\}/g, span)
        .replace(/\{workers\}/g, workers > 0 ? String(workers) : '');
    }
    if (workers > 0) {
      return 'Look at your last ' + span + ' of asks and keep working until goals are truly complete. The main worker should not do work; delegate to ' + workers + ' internal workers. Do not stop.';
    }
    return 'Look at your last ' + span + ' of asks and keep working until goals are truly complete. Use all internal workers; do not stop.';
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
    });
  }

  function toStorage(settings) {
    const s = sanitize(settings);
    return {
      [KEYS.enabled]: s.enabled,
      [KEYS.everyMin]: s.everyMin,
      [KEYS.windowHours]: s.windowHours,
      [KEYS.customMessage]: s.customMessage,
    };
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
  function setComposerText(el, text) {
    el.focus();
    const isField = el.tagName === 'TEXTAREA' || el.tagName === 'INPUT';
    // Prefer a real edit command: React-based chat composers only enable Send for trusted
    // text insertion (execCommand), not for a plain value/textContent write.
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
      } else if (typeof document.execCommand === 'function') {
        if (document.execCommand('insertText', false, text)) return;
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
    el.textContent = text;
    try {
      const evt = typeof InputEvent === 'function'
        ? new InputEvent('input', { bubbles: true, inputType: 'insertText', data: text })
        : new Event('input', { bubbles: true });
      el.dispatchEvent(evt);
    } catch (_) {
      el.dispatchEvent({ type: 'input', bubbles: true });
    }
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
      const deadline = Date.now() + (timeoutMs || 1500);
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
  // Writes the composer and sends, then verifies the site actually accepted the message
  // (the composer clears). Returns { ok, method?, reason? }.
  async function sendMessage(options, text) {
    const opts = options || {};
    if (typeof document === 'undefined') return { ok: false, reason: 'no document' };
    const composer = firstVisible(opts.composerSelectors || DEFAULT_COMPOSER_SELECTORS);
    if (!composer) return { ok: false, reason: 'no composer' };
    // Never overwrite an unsent draft the user is typing.
    if (composerText(composer)) return { ok: false, reason: 'composer draft' };
    try { setComposerText(composer, text); } catch (e) { return { ok: false, reason: 'composer write failed' }; }
    // Try the Send button first (it may be disabled for a tick after the input event).
    const button = await whenSendEnabled(opts, 2500);
    if (button) {
      try { button.click(); } catch (e) { /* fall through to Enter */ }
      if (await whenComposerEmpty(composer, 3000)) return { ok: true, method: 'button' };
    }
    // Fallback: press Enter, then verify again.
    try { pressEnter(composer); } catch (e) { return { ok: false, reason: 'send failed' }; }
    if (await whenComposerEmpty(composer, 3000)) return { ok: true, method: 'enter' };
    return { ok: false, reason: 'send not confirmed' };
  }

  // Content-script mount. options: { marker, composerSelectors, sendButtonSelectors }
  function attachContentScript(options) {
    const opts = options || {};
    const marker = opts.marker || 'auto-approve';
    const hasChrome = typeof chrome !== 'undefined' && chrome.storage;
    if (!hasChrome) return null;
    const store = chrome.storage;
    let settings = { ...DEFAULTS };
    let lastAt = 0;
    let timer = null;
    function check() {
      if (!lastAt) {
        // First run: start the clock now instead of firing immediately when nudge is enabled.
        lastAt = Date.now();
        try { store.local.set({ [KEYS.lastAt]: lastAt }); } catch (_) {}
        return;
      }
      if (due(settings, lastAt, Date.now())) {
        lastAt = Date.now();
        try { store.local.set({ [KEYS.lastAt]: lastAt }); } catch (_) {}
        // No visible toast: the sent message itself (in the chat) is the feedback.
        Promise.resolve(sendMessage(opts, message(settings, opts))).catch(() => {});
      }
    }

    Promise.all([
      store[STORAGE_AREA].get(storageDefaults()),
      store.local.get({ [KEYS.lastAt]: 0 }),
    ]).then(([rawSettings, rawLocal]) => {
      settings = fromStorage(rawSettings);
      lastAt = Number(rawLocal && rawLocal[KEYS.lastAt]) || 0;
      check();
    }).catch(() => {});
    if (store.onChanged && store.onChanged.addListener) {
      store.onChanged.addListener((ch, area) => {
        if (area === STORAGE_AREA && (ch[KEYS.enabled] || ch[KEYS.everyMin] || ch[KEYS.windowHours] || ch[KEYS.customMessage])) {
          const wasEnabled = settings.enabled;
          const next = { ...settings };
          if (ch[KEYS.enabled]) next.enabled = ch[KEYS.enabled].newValue;
          if (ch[KEYS.everyMin]) next.everyMin = ch[KEYS.everyMin].newValue;
          if (ch[KEYS.windowHours]) next.windowHours = ch[KEYS.windowHours].newValue;
          if (ch[KEYS.customMessage]) next.customMessage = ch[KEYS.customMessage].newValue;
          settings = sanitize(next);
          // Re-enabling starts a fresh interval instead of firing right away.
          if (!wasEnabled && settings.enabled) {
            lastAt = Date.now();
            try { store.local.set({ [KEYS.lastAt]: lastAt }); } catch (_) {}
          }
          check();
        }
        if (area === 'local' && ch[KEYS.lastAt]) lastAt = Number(ch[KEYS.lastAt].newValue) || 0;
      });
    }
    timer = setInterval(check, CHECK_MS);
    // Popup "Send now": run one nudge immediately, regardless of the interval, and report the result.
    let onMessage = null;
    if (typeof chrome !== 'undefined' && chrome.runtime && chrome.runtime.onMessage) {
      onMessage = (msg, sender, sendResponse) => {
        if (!msg || msg.type !== SEND_NOW_TYPE) return undefined;
        if (typeof msg.customMessage === 'string') {
          settings = sanitize({ ...settings, customMessage: msg.customMessage });
        }
        lastAt = Date.now();
        try { store.local.set({ [KEYS.lastAt]: lastAt }); } catch (_) {}
        Promise.resolve(sendMessage(opts, message(settings, opts))).then((result) => {
          sendResponse({ ok: !!result.ok, method: result.method || null, reason: result.reason || null });
        }).catch(() => sendResponse({ ok: false, reason: 'send failed' }));
        return true;
      };
      try { chrome.runtime.onMessage.addListener(onMessage); } catch (_) {}
    }
    const stop = () => {
      if (timer) { clearInterval(timer); timer = null; }
      if (onMessage) { try { chrome.runtime.onMessage.removeListener(onMessage); } catch (_) {} onMessage = null; }
    };
    return { stop, check };
  }

  // Popup controls: #nudgeEnabled, #nudgeEveryMin, #nudgeWindowHours, #nudgeCustomMessage. No-op if absent.
  function attachPopup() {
    if (typeof document === 'undefined' || typeof chrome === 'undefined' || !chrome.storage) return;
    const $ = (id) => document.getElementById(id);
    const enabled = $('nudgeEnabled');
    if (!enabled) return;
    const every = $('nudgeEveryMin');
    const hours = $('nudgeWindowHours');
    const custom = $('nudgeCustomMessage');
    function render(s) {
      enabled.checked = !!s.enabled;
      if (every) every.value = String(s.everyMin);
      if (hours) hours.value = String(s.windowHours);
      if (custom && custom.value !== s.customMessage) custom.value = s.customMessage;
    }
    const load = () => chrome.storage[STORAGE_AREA].get(storageDefaults(), (raw) => render(fromStorage(raw)));
    load();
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
      const s = sanitize({ customMessage: custom.value });
      if (custom.value !== s.customMessage) custom.value = s.customMessage;
      chrome.storage[STORAGE_AREA].set({ [KEYS.customMessage]: s.customMessage });
    };
    if (custom) custom.addEventListener('change', saveCustom);
    chrome.storage.onChanged.addListener((ch, area) => {
      if (area !== STORAGE_AREA) return;
      if (ch[KEYS.enabled] || ch[KEYS.everyMin] || ch[KEYS.windowHours] || ch[KEYS.customMessage]) load();
    });
    const sendNow = $('nudgeSendNow');
    const sendStatus = $('nudgeSendStatus');
    if (sendNow) {
      sendNow.addEventListener('click', () => {
        const payload = { type: SEND_NOW_TYPE };
        if (custom) payload.customMessage = sanitize({ customMessage: custom.value }).customMessage;
        saveCustom();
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
              if (res.ok) setStatus(res.method === 'button' ? 'Sent (Send button).' : 'Sent (Enter).');
              else setStatus('Not sent: ' + (res.reason || 'unknown'));
            });
          } catch (e) { setStatus('No nudge content script in this tab. Open the site and reload.'); }
        });
      });
    }
  }

  return { DEFAULTS, LIMITS, KEYS, STORAGE_AREA, SEND_NOW_TYPE, DEFAULT_COMPOSER_SELECTORS, DEFAULT_SEND_SELECTORS, sanitize, message, due, fromStorage, toStorage, sendMessage, attachContentScript, attachPopup };
})();

if (typeof globalThis !== 'undefined') globalThis.NudgeMode = NudgeMode;
if (typeof module !== 'undefined' && module.exports) module.exports = NudgeMode;
