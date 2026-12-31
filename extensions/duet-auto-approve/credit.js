'use strict';

// Dedicated Claude Duet credit parser, identity check, boundary evaluator,
// and optional MV3 background reader (request-bound, read-only, same profile).
// Exposes DuetCredit on globalThis and module.exports for node --test.
const DuetCredit = (() => {
  const USAGE_URL = 'https://claude.ai/settings/usage';
  const USAGE_LANDING_URL = 'https://claude.ai/new#settings/usage';
  const DEFAULT_CAP_CENTS = 49500;
  const MAX_AGE_SECONDS = 60;
  const CHECK_MESSAGE = 'duet:credit-check';
  const HEADING_RE = /^claude duet credit$/i;
  const PLAN_FALLBACK_RE = /claude duet is using your plan/i;
  const MONEY_LINE_RE = /^\$(\d+(?:,\d{3})*(?:\.\d{1,2})?)\s*\/\s*\$(\d+(?:,\d{3})*(?:\.\d{1,2})?)\s+used$/i;

  function isSafeNonNegInt(v) {
    return typeof v === 'number' && Number.isInteger(v) && v >= 0 && Number.isSafeInteger(v);
  }

  function isValidAge(v) {
    return typeof v === 'number' && Number.isFinite(v) && v >= 0 && v < MAX_AGE_SECONDS;
  }

  function parseDollarsToCents(raw) {
    if (typeof raw !== 'string') return null;
    const clean = raw.replace(/,/g, '').trim();
    const m = /^(\d+)(?:\.(\d{1,2}))?$/.exec(clean);
    if (!m) return null;
    const dollars = Number(m[1]);
    const cents = m[2] ? Number(m[2].padEnd(2, '0')) : 0;
    if (!Number.isSafeInteger(dollars) || !Number.isInteger(cents)) return null;
    const total = dollars * 100 + cents;
    return Number.isSafeInteger(total) ? total : null;
  }

  // Strictly scopes parsing to the dedicated "Claude Duet credit" section.
  // Drops empty/decorative lines, ignores general weekly % indicators, and
  // fails closed on missing or contradictory dollar lines.
  function parseUsageSection(rawText) {
    const empty = { found: false, spentCents: null, grantCents: null, planFallback: false };
    if (typeof rawText !== 'string' || !rawText.trim()) return empty;
    const lines = rawText
      .split(/\r?\n/)
      .map((line) => line.replace(/[\u200b-\u200d\u2060\ufeff]/g, '').replace(/\s+/g, ' ').trim())
      .filter(Boolean);
    const startIdx = lines.findIndex((line) => HEADING_RE.test(line));
    if (startIdx < 0) return empty;
    const moneyMatches = [];
    let planFallback = false;
    for (let i = startIdx + 1; i < lines.length; i++) {
      const line = lines[i];
      if (PLAN_FALLBACK_RE.test(line)) {
        planFallback = true;
        continue;
      }
      const m = MONEY_LINE_RE.exec(line);
      if (m) {
        const spentCents = parseDollarsToCents(m[1]);
        const grantCents = parseDollarsToCents(m[2]);
        if (spentCents === null || grantCents === null) return empty;
        moneyMatches.push({ spentCents, grantCents });
        continue;
      }
      if (/used up|resets/i.test(line)) continue;
      // Stop at the next heading/unrelated line even if no money line was found yet.
      if (moneyMatches.length > 0 || !line.endsWith('...')) break;
    }
    if (moneyMatches.length !== 1) return empty;
    const { spentCents, grantCents } = moneyMatches[0];
    return { found: true, spentCents, grantCents, planFallback };
  }

  // Local equality check on both account and workspace independently.
  function sameIdentity(a, b) {
    if (!a || !b || typeof a !== 'object' || typeof b !== 'object') return false;
    if (typeof a.account !== 'string' || !a.account.trim()) return false;
    if (typeof b.account !== 'string' || !b.account.trim()) return false;
    if (typeof a.workspace !== 'string' || !a.workspace.trim()) return false;
    if (typeof b.workspace !== 'string' || !b.workspace.trim()) return false;
    return a.account.trim() === b.account.trim() && a.workspace.trim() === b.workspace.trim();
  }

  function isAllowedDuetSenderUrl(href) {
    if (typeof href !== 'string') return false;
    try {
      const u = new URL(href);
      return u.origin === 'https://claude.ai' && /^\/duet\/?$/i.test(u.pathname);
    } catch (_) {
      return false;
    }
  }

  function readIdentityFromDocument(doc) {
    const d = doc || (typeof document !== 'undefined' ? document : null);
    if (!d || typeof d.querySelector !== 'function') return { account: '', workspace: '' };
    const pick = (names) => {
      for (const n of names) {
        const el = d.querySelector('[' + n + ']');
        const v = el && el.getAttribute(n);
        if (v && String(v).trim()) return String(v).trim();
      }
      return '';
    };
    return {
      account: pick(['data-account-id', 'data-user-id']),
      workspace: pick(['data-workspace-id', 'data-org-id']),
    };
  }

  function isAllowedUsageUrl(href) {
    if (typeof href !== 'string') return false;
    try {
      const u = new URL(href);
      if (u.origin !== 'https://claude.ai') return false;
      if (u.pathname === '/settings/usage' || u.pathname === '/settings/usage/') return true;
      if ((u.pathname === '/new' || u.pathname === '/new/') && u.hash === '#settings/usage') return true;
      return false;
    } catch (_) {
      return false;
    }
  }

  // Precedence: hold > automatic pause > validity > exhaustion > available.
  function evaluateCredit(input) {
    if (!input || typeof input !== 'object') return { allow: false, reason: 'unknown' };
    if (input.held === true) return { allow: false, reason: 'held' };
    const automatic = input.automatic !== false;
    if (automatic && input.enabled === false) return { allow: false, reason: 'paused' };
    if (input.sameAccount !== true) return { allow: false, reason: 'unknown' };
    if (!isValidAge(input.ageSeconds)) return { allow: false, reason: 'unknown' };
    if (!isSafeNonNegInt(input.grantCents) || input.grantCents <= 0) return { allow: false, reason: 'unknown' };
    if (!isSafeNonNegInt(input.spentCents)) return { allow: false, reason: 'unknown' };
    if (input.spentCents > input.grantCents) return { allow: false, reason: 'unknown' };
    if (typeof input.planFallback !== 'boolean') return { allow: false, reason: 'unknown' };
    let cap = DEFAULT_CAP_CENTS;
    if (input.capCents !== undefined) {
      if (!isSafeNonNegInt(input.capCents)) return { allow: false, reason: 'unknown' };
      cap = input.capCents;
    }
    const effectiveCap = Math.min(input.grantCents, cap, DEFAULT_CAP_CENTS);
    if (input.planFallback === true || input.spentCents >= effectiveCap) {
      return { allow: false, reason: 'exhausted' };
    }
    return { allow: true, reason: 'available' };
  }

  // Content-script helper: asks the MV3 background worker for a fresh read-only probe.
  function requestCreditCheck(payload) {
    if (typeof chrome === 'undefined' || !chrome.runtime || typeof chrome.runtime.sendMessage !== 'function') {
      return Promise.resolve({ allow: false, reason: 'unknown' });
    }
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage({ type: CHECK_MESSAGE, ...(payload || {}) }, (res) => {
          const err = chrome.runtime && chrome.runtime.lastError;
          if (err || !res || typeof res !== 'object') return resolve({ allow: false, reason: 'unknown' });
          if (res.fresh === false) return resolve({ allow: false, reason: typeof res.reason === 'string' ? res.reason : 'unknown' });
          if (typeof res.ageSeconds === 'number' && !isValidAge(res.ageSeconds)) return resolve({ allow: false, reason: 'unknown' });
          resolve({ allow: res.allow === true, reason: typeof res.reason === 'string' ? res.reason : 'unknown' });
        });
      } catch (_) {
        resolve({ allow: false, reason: 'unknown' });
      }
    });
  }

  // DOM extractor injected strictly on the usage page via chrome.scripting.executeScript.
  // Returns only the scoped section text and identity attributes without retaining cookies/raw page.
  function domExtractUsage() {
    const pick = (names) => {
      for (const n of names) {
        const el = document.querySelector('[' + n + ']');
        const v = el && el.getAttribute(n);
        if (v && String(v).trim()) return String(v).trim();
      }
      return '';
    };
    const identity = {
      account: pick(['data-account-id', 'data-user-id']),
      workspace: pick(['data-workspace-id', 'data-org-id']),
    };
    let sectionText = '';
    const sections = document.querySelectorAll('section, [data-testid="duet-credit"]');
    for (const s of sections) {
      const t = (s.innerText || s.textContent || '').trim();
      if (/^claude duet credit\b/im.test(t)) {
        sectionText = t;
        break;
      }
    }
    return { sectionText, identity, url: String(location.href || '') };
  }

  function waitTabComplete(tabId, timeoutMs) {
    return new Promise((resolve) => {
      let done = false;
      const finish = (ok) => {
        if (done) return;
        done = true;
        try { chrome.tabs.onUpdated.removeListener(onUpd); } catch (_) {}
        clearTimeout(timer);
        resolve(ok);
      };
      const onUpd = (id, info) => {
        if (id === tabId && info.status === 'complete') finish(true);
      };
      const timer = setTimeout(() => finish(false), timeoutMs || 10000);
      try {
        chrome.tabs.onUpdated.addListener(onUpd);
        chrome.tabs.get(tabId, (tab) => {
          if (tab && tab.status === 'complete') finish(true);
        });
      } catch (_) {
        finish(false);
      }
    });
  }

  async function readUsageInTab(tabId) {
    if (!chrome.scripting || typeof chrome.scripting.executeScript !== 'function') return null;
    const results = await chrome.scripting.executeScript({ target: { tabId }, func: domExtractUsage });
    return results && results[0] && results[0].result ? results[0].result : null;
  }

  // Request-bound MV3 background reader: ALWAYS performs a fresh independent load
  // in a new inactive usage tab (never reuses a stale open usage tab DOM), observes
  // the official redirect, requires the exact section and same account/workspace,
  // enforces ageSeconds < MAX_AGE_SECONDS, and closes only the tab it created.
  async function probeCreditBackground(msg) {
    const enabled = msg && typeof msg.enabled === 'boolean' ? msg.enabled : true;
    const held = !!(msg && msg.held === true);
    const automatic = msg && msg.automatic === false ? false : true;
    if (held) return { allow: false, reason: 'held', fresh: false };
    if (automatic && !enabled) return { allow: false, reason: 'paused', fresh: false };
    const expectedId = msg && msg.identity ? msg.identity : null;
    const loadStartedAt = Date.now();
    let createdTabId = null;
    try {
      const created = await chrome.tabs.create({ url: USAGE_URL, active: false });
      createdTabId = created.id;
      const ok = await waitTabComplete(createdTabId, 10000);
      if (!ok) return { allow: false, reason: 'unknown', fresh: false };
      const usageTab = await chrome.tabs.get(createdTabId);
      if (!usageTab || !isAllowedUsageUrl(usageTab.url || '')) {
        return { allow: false, reason: 'unknown', fresh: false };
      }
      const snap = await readUsageInTab(usageTab.id);
      if (!snap || !isAllowedUsageUrl(snap.url)) return { allow: false, reason: 'unknown', fresh: false };
      const parsed = parseUsageSection(snap.sectionText);
      if (!parsed.found) return { allow: false, reason: 'unknown', fresh: false };
      const sameAccount = expectedId ? sameIdentity(expectedId, snap.identity) : false;
      const ageSeconds = (Date.now() - loadStartedAt) / 1000;
      const decision = evaluateCredit({
        enabled,
        held,
        automatic,
        sameAccount,
        ageSeconds,
        spentCents: parsed.spentCents,
        grantCents: parsed.grantCents,
        capCents: DEFAULT_CAP_CENTS,
        planFallback: parsed.planFallback,
      });
      return { ...decision, ageSeconds, fresh: isValidAge(ageSeconds) };
    } catch (_) {
      return { allow: false, reason: 'unknown', fresh: false };
    } finally {
      if (createdTabId !== null) {
        try { await chrome.tabs.remove(createdTabId); } catch (_) {}
      }
    }
  }

  // Register background listener only inside the MV3 service worker context.
  if (typeof chrome !== 'undefined' && chrome.tabs && chrome.runtime && chrome.runtime.onMessage && typeof window === 'undefined') {
    chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
      if (!msg || msg.type !== CHECK_MESSAGE) return undefined;
      const senderUrl = sender && sender.tab && sender.tab.url;
      if (!isAllowedDuetSenderUrl(senderUrl)) {
        sendResponse({ allow: false, reason: 'unknown', fresh: false });
        return true;
      }
      probeCreditBackground(msg).then(sendResponse, () => sendResponse({ allow: false, reason: 'unknown', fresh: false }));
      return true;
    });
  }

  return {
    USAGE_URL,
    USAGE_LANDING_URL,
    DEFAULT_CAP_CENTS,
    MAX_AGE_SECONDS,
    CHECK_MESSAGE,
    parseUsageSection,
    sameIdentity,
    isAllowedDuetSenderUrl,
    readIdentityFromDocument,
    isAllowedUsageUrl,
    evaluateCredit,
    requestCreditCheck,
  };
})();

if (typeof globalThis !== 'undefined') globalThis.DuetCredit = DuetCredit;
if (typeof module !== 'undefined' && module.exports) module.exports = DuetCredit;
