// Muse Auto-Approve (MV3 content script).
// Auto-clicks Allow / Always allow on Muse approval cards, unless the card matches the
// configurable denylist (purchases/billing and destructive actions). Clicks are deduplicated
// per card. Runs in the page; the pure decision logic is also exported for Node unit tests.
(() => {
  "use strict";

  const VERSION = "1.0.0";
  const MARKER = "muse-auto-approve";

  const DEFAULTS = {
    enabled: true,
    // Cards whose text matches any of these are left for a human.
    denyPatterns: [
      // Purchases / payments / billing
      "\\bpurchase", "\\bcheck\\s?out\\b", "\\bpayment", "\\bpay\\s+(now|with)\\b", "\\bcredit\\s*card",
      "\\bdebit\\s*card", "\\bbilling\\b", "\\bsubscribe\\b", "\\bsubscription\\b", "\\bupgrade\\s+(plan|to)\\b",
      "\\bbuy\\b", "\\bplace\\s+(an\\s+)?order\\b", "\\badd\\s+(a\\s+)?payment", "\\bstripe\\b", "\\bpaypal\\b",
      // Destructive actions
      "\\brm\\s+(-[a-z]*\\s+)*-[a-z]*r", "\\brm\\s+-rf\\b", "\\bgit\\s+checkout\\s+(-f|--force)\\b",
      "\\bgit\\s+reset\\s+--hard\\b", "\\bgit\\s+clean\\s+-[a-z]*f", "\\bgit\\s+branch\\s+-D\\b",
      "\\bgit\\s+push\\b[^\\n]*\\s(--force(?!-with-lease)\\b|-f\\b)", "\\bforce[\\s-]?push",
      "\\b(delete|drop|destroy|wipe|erase|truncate|purge)\\b", "\\bformat\\s+(disk|drive)\\b",
      "\\bmkfs\\b", "\\bdd\\s+if=", "\\bshut\\s?down\\b", "\\breboot\\b", "\\bdeactivat(e|ion)\\b",
      "\\b(log\\s?out|sign\\s?out)\\b", "\\brevoke\\b"
    ],
    // Buttons considered an approval, in priority order (Always allow first).
    approveLabels: ["always allow", "allow", "approve", "allow once", "allow for this task", "confirm", "continue"]
  };

  const norm = (s) => String(s == null ? "" : s).replace(/\s+/g, " ").trim();

  function compilePatterns(list) {
    const out = [];
    for (const p of list || []) {
      try { out.push(p instanceof RegExp ? p : new RegExp(p, "i")); } catch (_) {}
    }
    return out;
  }

  // Pure: returns a deny reason string, or null when the card may be auto-approved.
  function denyReason(cardText, attrs, patterns) {
    const a = attrs || {};
    if (a["data-maa-purchase"] != null && a["data-maa-purchase"] !== "false") return "purchase (data-maa-purchase)";
    if (a["data-maa-deny"] != null && a["data-maa-deny"] !== "false") return "denylist (data-maa-deny)";
    const text = norm(cardText);
    for (const re of patterns || compilePatterns(DEFAULTS.denyPatterns)) {
      const m = text.match(re);
      if (m) return "denylist match: " + m[0];
    }
    return null;
  }

  // Pure: choose the approval button from [{label, disabled}] — prefers "Always allow".
  function chooseApproveIndex(buttons, approveLabels) {
    const order = (approveLabels || DEFAULTS.approveLabels).map((s) => s.toLowerCase());
    let best = -1, bestRank = Infinity;
    (buttons || []).forEach((b, i) => {
      if (b.disabled) return;
      const l = norm(b.label).toLowerCase();
      const rank = order.indexOf(l);
      if (rank >= 0 && rank < bestRank) { best = i; bestRank = rank; }
    });
    return best;
  }

  // Pure decision for one card. state is a Set of already-clicked card keys (dedup).
  function decide(card, opts, state) {
    const o = Object.assign({}, DEFAULTS, opts || {});
    if (!o.enabled) return { action: "skip", reason: "disabled" };
    if (state && card.key != null && state.has(card.key)) return { action: "skip", reason: "already clicked" };
    const why = denyReason(card.text, card.attrs, compilePatterns(o.denyPatterns));
    if (why) return { action: "hold", reason: why };
    const idx = chooseApproveIndex(card.buttons, o.approveLabels);
    if (idx < 0) return { action: "skip", reason: "no approval button" };
    return { action: "approve", buttonIndex: idx };
  }

  const api = { VERSION, DEFAULTS, denyReason, chooseApproveIndex, decide, compilePatterns };
  if (typeof module !== "undefined" && module.exports && typeof window === "undefined") {
    module.exports = api;
    return;
  }
  if (typeof document === "undefined" || typeof window === "undefined") return;

  // ---------- Browser runtime ----------
  const GEN = (Number(window.__museAutoApproveGen) || 0) + 1;
  window.__museAutoApproveGen = GEN;
  if (typeof window.__museAutoApproveCleanup === "function") {
    try { window.__museAutoApproveCleanup(); } catch (_) {}
  }
  window.__museAutoApproveVersion = VERSION;

  const SCAN_MS = 1500;
  const RETRY_MS = 4000;
  const MAX_ATTEMPTS = 3;
  const CARD_SELECTOR = '[data-testid="hatch-inline-approval-card"], [data-maa-card]';

  let settings = { enabled: DEFAULTS.enabled, denyPatterns: DEFAULTS.denyPatterns.slice(), approveLabels: DEFAULTS.approveLabels.slice() };
  let approvedCount = 0;
  let heldCount = 0;
  let lastAction = "idle";
  const clicked = new WeakSet();
  const attempts = new WeakMap();
  const store = (typeof chrome !== "undefined" && chrome.storage && chrome.storage.local) ? chrome.storage.local : null;

  const label = (b) => norm(b.innerText || b.textContent || b.getAttribute("aria-label") || b.value);
  const visible = (el) => {
    if (!el || !el.isConnected) return false;
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return false;
    const s = getComputedStyle(el);
    return s.display !== "none" && s.visibility !== "hidden" && s.opacity !== "0";
  };
  const disabled = (b) => Boolean(b.disabled || b.getAttribute("aria-disabled") === "true");

  function attrsOf(card) {
    const out = {};
    for (const el of [card, ...card.querySelectorAll("[data-maa-purchase], [data-maa-deny]")]) {
      for (const at of ["data-maa-purchase", "data-maa-deny"]) {
        if (el.hasAttribute && el.hasAttribute(at)) out[at] = el.getAttribute(at);
      }
    }
    return out;
  }

  function findCards() {
    const cards = new Set([...document.querySelectorAll(CARD_SELECTOR)]);
    // Fallback: connector action cards whose primary allow button is marked.
    for (const b of document.querySelectorAll('[data-hatch-approval-primary-action="true"]')) {
      let c = b;
      for (let i = 0; i < 8 && c.parentElement; i++) {
        c = c.parentElement;
        if (c.matches && c.matches(CARD_SELECTOR)) break;
        const btns = [...c.querySelectorAll('button, [role="button"]')].map((x) => label(x).toLowerCase());
        if (btns.some((l) => /^(deny|decline|don't allow|don’t allow|cancel|reject)$/.test(l))) break;
      }
      cards.add(c);
    }
    // Drop nested cards so an outer container isn't processed twice.
    const list = [...cards];
    return list.filter((c) => !list.some((o) => o !== c && o.contains(c)));
  }

  function scan() {
    if (superseded()) return;
    let pending = 0;
    for (const card of findCards()) {
      if (!visible(card)) continue;
      if (clicked.has(card) || card.getAttribute("data-" + MARKER) === "approved") continue;
      const btns = [...card.querySelectorAll('button, [role="button"]')].filter((b) => visible(b));
      if (!btns.length) continue;
      pending++;
      const d = decide(
        { text: card.innerText || card.textContent || "", attrs: attrsOf(card), buttons: btns.map((b) => ({ label: label(b), disabled: disabled(b) })) },
        settings,
        null
      );
      if (d.action === "hold") {
        if (card.getAttribute("data-" + MARKER) !== "held") {
          card.setAttribute("data-" + MARKER, "held");
          card.setAttribute("data-" + MARKER + "-reason", d.reason);
          heldCount++;
          lastAction = "held: " + d.reason;
        }
        continue;
      }
      if (d.action !== "approve") continue;
      const st = attempts.get(card) || { n: 0, at: 0 };
      if (st.n >= MAX_ATTEMPTS || Date.now() - st.at < RETRY_MS) continue;
      const target = btns[d.buttonIndex];
      clicked.add(card);
      st.n++; st.at = Date.now(); attempts.set(card, st);
      card.setAttribute("data-" + MARKER, "approved");
      try { target.click(); } catch (_) {}
      approvedCount++;
      lastAction = "clicked " + label(target) + " " + new Date().toLocaleTimeString();
      if (store) store.set({ maaApprovedCount: approvedCount });
    }
    renderBadge(pending);
  }

  let badge = document.getElementById(MARKER + "-badge");
  let clickBound = false;
  function onBadgeClick() {
    if (superseded()) return;
    settings.enabled = !settings.enabled;
    if (store) store.set({ maaEnabled: settings.enabled });
    lastAction = settings.enabled ? "enabled" : "disabled";
    scan();
  }
  function renderBadge(pending) {
    if (!document.documentElement) return;
    if (!badge || !badge.isConnected) {
      badge = document.createElement("div");
      badge.id = MARKER + "-badge";
      badge.setAttribute("data-" + MARKER, "badge");
      badge.style.cssText = "position:fixed;right:12px;bottom:90px;z-index:2147483647;font:12px/1.4 -apple-system,system-ui,sans-serif;padding:4px 9px;border-radius:999px;cursor:pointer;user-select:none;box-shadow:0 1px 4px rgba(0,0,0,.25);opacity:.85";
      badge.title = "Muse Auto-Approve v" + VERSION + ": click to toggle";
      document.documentElement.appendChild(badge);
    }
    if (!clickBound) { badge.addEventListener("click", onBadgeClick); clickBound = true; }
    // Only write when values differ, so unchanged scans cause no DOM churn or flashing.
    const text = "Muse auto-approve: " + (settings.enabled ? "ON" : "OFF") + " \u00b7 " + approvedCount + (heldCount ? " \u00b7 held " + heldCount : "");
    if (badge.textContent !== text) badge.textContent = text;
    const bg = settings.enabled ? "rgb(99, 61, 214)" : "rgb(95, 99, 104)";
    if (badge.style.backgroundColor !== bg) badge.style.background = bg;
    if (badge.style.color !== "rgb(255, 255, 255)") badge.style.color = "#fff";
    if (badge.dataset.pending !== String(pending)) badge.dataset.pending = String(pending);
    if (badge.dataset.last !== lastAction) badge.dataset.last = lastAction;
    if (badge.dataset.version !== VERSION) badge.dataset.version = VERSION;
  }

  let observer = null, intervalId = null, timer = null;
  function superseded() {
    if ((Number(window.__museAutoApproveGen) || GEN) === GEN) return false;
    cleanup();
    return true;
  }
  function schedule() { if (timer) return; timer = setTimeout(() => { timer = null; scan(); }, 250); }
  function isBadgeNode(n) {
    if (!n) return false;
    const el = n.nodeType === 1 ? n : n.parentElement;
    if (!el) return false;
    const b = badge && badge.isConnected ? badge : document.getElementById(MARKER + "-badge");
    return Boolean(b && (el === b || b.contains(el)));
  }
  function cleanup() {
    try { if (observer) observer.disconnect(); } catch (_) {}
    if (intervalId) { clearInterval(intervalId); intervalId = null; }
    if (timer) { clearTimeout(timer); timer = null; }
    const b = document.getElementById(MARKER + "-badge");
    if (b) { try { b.removeEventListener("click", onBadgeClick); } catch (_) {} }
  }
  window.__museAutoApproveCleanup = cleanup;

  function applyStored(r) {
    settings.enabled = r.maaEnabled !== false;
    if (Array.isArray(r.maaDenyPatterns)) settings.denyPatterns = r.maaDenyPatterns;
    if (Array.isArray(r.maaApproveLabels) && r.maaApproveLabels.length) settings.approveLabels = r.maaApproveLabels;
    approvedCount = Math.max(approvedCount, Number(r.maaApprovedCount) || 0);
  }

  function start() {
    observer = new MutationObserver((records) => {
      for (const rec of records) {
        if (isBadgeNode(rec.target)) continue;
        if (rec.type === "childList") {
          const changed = [...rec.addedNodes, ...rec.removedNodes];
          if (changed.length && changed.every((n) => n.nodeType === 1 && n.id === MARKER + "-badge")) continue;
        }
        schedule();
        return;
      }
    });
    if (store) {
      store.get({ maaEnabled: true, maaDenyPatterns: null, maaApproveLabels: null, maaApprovedCount: 0 }, (r) => {
        applyStored(r || {});
        scan();
      });
      chrome.storage.onChanged.addListener((ch, area) => {
        if (area !== "local") return;
        if (ch.maaEnabled) settings.enabled = ch.maaEnabled.newValue !== false;
        if (ch.maaDenyPatterns) settings.denyPatterns = Array.isArray(ch.maaDenyPatterns.newValue) ? ch.maaDenyPatterns.newValue : DEFAULTS.denyPatterns.slice();
        if (ch.maaApproveLabels) settings.approveLabels = Array.isArray(ch.maaApproveLabels.newValue) && ch.maaApproveLabels.newValue.length ? ch.maaApproveLabels.newValue : DEFAULTS.approveLabels.slice();
        scan();
      });
    }
    observer.observe(document.documentElement, { childList: true, subtree: true, characterData: true });
    intervalId = setInterval(scan, SCAN_MS);
    scan();
  }
  start();
})();
