'use strict';

// Shared optional nudge mode for all auto-approve extensions.
// When enabled, a page toast every N minutes (default 20) reminds the operator to review the
// last H hours (default 4) of asks and keep working until the goals are complete.
// Classic script: exposes NudgeMode on globalThis and module.exports for node --test.
const NudgeMode = (() => {
  const DEFAULTS = { enabled: false, everyMin: 20, windowHours: 4 };
  const LIMITS = { everyMinMin: 1, everyMinMax: 1440, windowHoursMin: 1, windowHoursMax: 24 };
  const KEYS = {
    enabled: 'nudgeEnabled',
    everyMin: 'nudgeEveryMin',
    windowHours: 'nudgeWindowHours',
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
    return out;
  }

  function message(settings) {
    const s = sanitize(settings);
    const span = s.windowHours === 1 ? '1 hour' : s.windowHours + ' hours';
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
    return sanitize({ enabled: r[KEYS.enabled], everyMin: r[KEYS.everyMin], windowHours: r[KEYS.windowHours] });
  }

  function toStorage(settings) {
    const s = sanitize(settings);
    return { [KEYS.enabled]: s.enabled, [KEYS.everyMin]: s.everyMin, [KEYS.windowHours]: s.windowHours };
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
    if (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT') {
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
  // Writes the composer and sends. Returns a Promise<{ ok, method?, reason? }>.
  async function sendMessage(options, text) {
    const opts = options || {};
    if (typeof document === 'undefined') return { ok: false, reason: 'no document' };
    const composer = firstVisible(opts.composerSelectors || DEFAULT_COMPOSER_SELECTORS);
    if (!composer) return { ok: false, reason: 'no composer' };
    // Never overwrite an unsent draft the user is typing.
    if (composerText(composer)) return { ok: false, reason: 'composer draft' };
    try { setComposerText(composer, text); } catch (e) { return { ok: false, reason: 'composer write failed' }; }
    const button = await whenSendEnabled(opts, 1500);
    if (button) {
      try { button.click(); return { ok: true, method: 'button' }; } catch (e) { /* fall through to Enter */ }
    }
    try {
      pressEnter(composer);
      return { ok: true, method: 'enter' };
    } catch (e) {
      return { ok: false, reason: 'send failed' };
    }
  }

  // Content-script mount. options: { marker, composerSelectors, sendButtonSelectors }
  function attachContentScript(options) {
    const opts = options || {};
    const marker = opts.marker || 'auto-approve';
    const hasChrome = typeof chrome !== 'undefined' && chrome.storage;
    if (!hasChrome) return null;
    const store = chrome.storage;
    const toastId = marker + '-nudge';
    let settings = { ...DEFAULTS };
    let lastAt = 0;
    let timer = null;
    let toast = null;

    function removeToast() {
      const el = document.getElementById(toastId);
      if (el) el.remove();
      toast = null;
    }
    function showToast(result) {
      if (!document.documentElement) return;
      removeToast();
      const el = document.createElement('div');
      el.id = toastId;
      el.setAttribute('data-' + marker + '-nudge', 'toast');
      el.setAttribute('data-' + marker + '-nudge-sent', result && result.ok ? result.method : 'no');
      el.setAttribute('role', 'alert');
      el.style.cssText = 'position:fixed;top:12px;left:50%;transform:translateX(-50%);z-index:2147483647;max-width:min(640px,90vw);font:13px/1.45 -apple-system,system-ui,sans-serif;background:#1f1f1f;color:#fff;padding:10px 14px;border-radius:8px;box-shadow:0 2px 10px rgba(0,0,0,.35)';
      const text = document.createElement('span');
      text.textContent = message(settings);
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.textContent = 'Dismiss';
      btn.style.cssText = 'margin-left:12px;padding:3px 10px;border-radius:6px;border:1px solid #666;background:#333;color:#fff;cursor:pointer';
      btn.addEventListener('click', () => {
        el.remove();
        toast = null;
      });
      el.appendChild(text);
      el.appendChild(btn);
      document.documentElement.appendChild(el);
      toast = el;
    }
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
        Promise.resolve(sendMessage(opts, message(settings))).then(showToast).catch(() => showToast({ ok: false, reason: 'send failed' }));
      }
    }

    Promise.all([
      store[STORAGE_AREA].get({ [KEYS.enabled]: DEFAULTS.enabled, [KEYS.everyMin]: DEFAULTS.everyMin, [KEYS.windowHours]: DEFAULTS.windowHours }),
      store.local.get({ [KEYS.lastAt]: 0 }),
    ]).then(([rawSettings, rawLocal]) => {
      settings = fromStorage(rawSettings);
      lastAt = Number(rawLocal && rawLocal[KEYS.lastAt]) || 0;
      check();
    }).catch(() => {});
    if (store.onChanged && store.onChanged.addListener) {
      store.onChanged.addListener((ch, area) => {
        if (area === STORAGE_AREA && (ch[KEYS.enabled] || ch[KEYS.everyMin] || ch[KEYS.windowHours])) {
          const wasEnabled = settings.enabled;
          const next = { ...settings };
          if (ch[KEYS.enabled]) next.enabled = ch[KEYS.enabled].newValue;
          if (ch[KEYS.everyMin]) next.everyMin = ch[KEYS.everyMin].newValue;
          if (ch[KEYS.windowHours]) next.windowHours = ch[KEYS.windowHours].newValue;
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
        lastAt = Date.now();
        try { store.local.set({ [KEYS.lastAt]: lastAt }); } catch (_) {}
        Promise.resolve(sendMessage(opts, message(settings))).then((result) => {
          showToast(result);
          sendResponse({ ok: !!result.ok, method: result.method || null, reason: result.reason || null });
        }).catch(() => sendResponse({ ok: false, reason: 'send failed' }));
        return true;
      };
      try { chrome.runtime.onMessage.addListener(onMessage); } catch (_) {}
    }
    const stop = () => {
      if (timer) { clearInterval(timer); timer = null; }
      if (onMessage) { try { chrome.runtime.onMessage.removeListener(onMessage); } catch (_) {} onMessage = null; }
      removeToast();
    };
    return { stop, check };
  }

  // Popup controls: #nudgeEnabled, #nudgeEveryMin, #nudgeWindowHours. No-op if the elements are absent.
  function attachPopup() {
    if (typeof document === 'undefined' || typeof chrome === 'undefined' || !chrome.storage) return;
    const $ = (id) => document.getElementById(id);
    const enabled = $('nudgeEnabled');
    if (!enabled) return;
    const every = $('nudgeEveryMin');
    const hours = $('nudgeWindowHours');
    function render(s) {
      enabled.checked = !!s.enabled;
      if (every) every.value = String(s.everyMin);
      if (hours) hours.value = String(s.windowHours);
    }
    const load = () => chrome.storage[STORAGE_AREA].get({ [KEYS.enabled]: DEFAULTS.enabled, [KEYS.everyMin]: DEFAULTS.everyMin, [KEYS.windowHours]: DEFAULTS.windowHours }, (raw) => render(fromStorage(raw)));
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
    chrome.storage.onChanged.addListener((ch, area) => {
      if (area !== STORAGE_AREA) return;
      if (ch[KEYS.enabled] || ch[KEYS.everyMin] || ch[KEYS.windowHours]) load();
    });
    const sendNow = $('nudgeSendNow');
    const sendStatus = $('nudgeSendStatus');
    if (sendNow) {
      sendNow.addEventListener('click', () => {
        if (sendStatus) sendStatus.textContent = 'Sending...';
        const setStatus = (text) => { if (sendStatus) sendStatus.textContent = text; };
        if (typeof chrome === 'undefined' || !chrome.tabs || !chrome.tabs.query) { setStatus('No tab access.'); return; }
        chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
          const tab = tabs && tabs[0];
          if (!tab || tab.id === undefined) { setStatus('No active tab.'); return; }
          try {
            chrome.tabs.sendMessage(tab.id, { type: SEND_NOW_TYPE }, (res) => {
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
