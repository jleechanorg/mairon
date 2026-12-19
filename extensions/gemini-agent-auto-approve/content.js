(() => {
  "use strict";
  const GEN = (Number(window.__geminiAgentAutoApproveGen) || 0) + 1;
  window.__geminiAgentAutoApproveGen = GEN;
  if (typeof window.__geminiAgentAutoApproveCleanup === "function") {
    try { window.__geminiAgentAutoApproveCleanup(); } catch (_) {}
  } else if (window.__geminiAgentAutoApproveLoaded) {
    // Allow hot-upgrade over v1 injected script
  }
  window.__geminiAgentAutoApproveLoaded = true;
  const VERSION = "1.1.1";
  window.__geminiAgentAutoApproveVersion = VERSION;
  const MARKER = "gemini-agent-auto-approve";
  const SCAN_MS = 1500;
  const RETRY_MS = 4000;
  const MAX_ATTEMPTS = 3;

  // Commands we never auto-approve. Anything matching is left for a human.
  const DENY_PATTERNS = [
    /\bsudo\b/i,
    /\bmkfs\b|\bdiskutil\s+(erase|partition)/i,
    /\bdd\s+if=/i,
    /\bgit\s+push\b[^\n]*\s(--force(?!-with-lease)|-f)\b/i,
    /refs\/heads\/(main|master)[\s\S]{0,200}?\bforce=true/i,
    /\bgit\s+(reset\s+--hard|clean\s+-[a-z]*f)/i,
    /\bgh\s+repo\s+(delete|rename|archive)/i,
    /\bgh\s+api\b[^\n]*(-X|--method)\s+DELETE/i,
    /\bgit\s+branch\s+-D\b/,
    /\b(drop|truncate)\s+(table|database|schema)\b/i,
    /\bgcloud\b[^\n]*\b(delete|destroy)\b/i,
    /\bkubectl\s+delete\b/i,
    /\bshutdown\b|\breboot\b/i,
    /\b(curl|wget)\b[^\n]*\|\s*(ba)?sh\b/i,
    /\bchmod\s+-R\s+777\s+\//i,
    /\bsecurity\s+(find|dump)-/i,
    /\bgh\s+auth\s+(token|logout)/i,
    /\b(log\s?out|sign\s?out)\b/i
  ];

  function isSafeTmpTarget(tok) {
    const t = tok.replace(/^["']|["']$/g, "");
    if (!t || t.includes("..") || t === "/tmp" || t === "/tmp/" || t === "/working_dir" || t === "/working_dir/") return false;
    return /^(\/tmp\/[A-Za-z0-9._/@+-]+|\/working_dir\/[A-Za-z0-9._/@+-]+)$/.test(t);
  }

  function hasDangerousRm(cmd) {
    const parts = cmd.split(/(?:&&|\|\||;|\n|\|)/);
    for (const part of parts) {
      const m = part.match(/\brm\s+([^\n]+)/);
      if (!m) continue;
      const tokens = m[1].trim().split(/\s+/).filter(Boolean);
      let hasR = false, hasF = false;
      const targets = [];
      for (const tok of tokens) {
        if (tok === "--") continue;
        if (tok.startsWith("-") && targets.length === 0) {
          if (/[rR]/.test(tok) || tok === "--recursive") hasR = true;
          if (/f/.test(tok) || tok === "--force") hasF = true;
        } else {
          targets.push(tok);
        }
      }
      if (hasR && hasF) {
        if (targets.length === 0) return "rm -rf (no targets)";
        for (const tgt of targets) {
          if (!isSafeTmpTarget(tgt)) return "rm -rf outside /tmp or /working_dir: " + tgt;
        }
      }
    }
    return null;
  }

  let enabled = true;
  let approvedCount = 0;
  let lastAction = "idle";
  const attempts = new WeakMap();
  const store = (typeof chrome !== "undefined" && chrome.storage && chrome.storage.local) ? chrome.storage.local : null;

  const norm = (s) => (s || "").replace(/\s+/g, " ").trim();
  const label = (b) => norm(b.innerText || b.textContent || b.getAttribute("aria-label"));

  function visible(el) {
    if (!el || !el.isConnected) return false;
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return false;
    const s = getComputedStyle(el);
    return s.display !== "none" && s.visibility !== "hidden" && s.opacity !== "0";
  }
  const disabled = (b) => Boolean(b.disabled || b.getAttribute("aria-disabled") === "true");

  function cardFor(btn) {
    let c = btn;
    for (let i = 0; i < 12 && c.parentElement; i++) {
      c = c.parentElement;
      const t = c.innerText || "";
      if (/flagged as potentially unsafe/i.test(t) && /Run Command/i.test(t)) return c;
    }
    return null;
  }

  function commandText(card) {
    const t = card.innerText || "";
    const a = t.search(/\n\s*Command\s*\n/);
    const b = t.search(/Review actions and info/i);
    if (a >= 0 && b > a) return t.slice(a, b);
    return t;
  }

  function denyReason(card) {
    const cmd = commandText(card);
    const rmWhy = hasDangerousRm(cmd);
    if (rmWhy) return rmWhy;
    for (const re of DENY_PATTERNS) if (re.test(cmd)) return String(re);
    return null;
  }

  function findCards() {
    const buttons = [...document.querySelectorAll('button, [role="button"]')];
    const cards = new Map();
    for (const b of buttons) {
      const l = label(b).toLowerCase();
      if (l !== "allow" && l !== "don't allow" && l !== "don’t allow") continue;
      const card = cardFor(b);
      if (!card) continue;
      if (!cards.has(card)) cards.set(card, { allow: [], deny: [] });
      if (l === "allow") cards.get(card).allow.push(b); else cards.get(card).deny.push(b);
    }
    return cards;
  }

  function scan() {
    if (superseded()) return;
    const cards = findCards();
    let pending = 0;
    for (const [card, { allow, deny }] of cards) {
      const target = allow.find((b) => visible(b) && !disabled(b));
      if (!target || !deny.some(visible)) continue;
      pending++;
      if (!enabled) continue;
      const st = attempts.get(card) || { n: 0, at: 0 };
      if (st.n >= MAX_ATTEMPTS || Date.now() - st.at < RETRY_MS) continue;
      const reason = denyReason(card);
      if (reason) {
        card.setAttribute("data-" + MARKER, "held");
        card.setAttribute("data-" + MARKER + "-reason", reason);
        lastAction = "held: " + reason;
        st.n = MAX_ATTEMPTS; attempts.set(card, st);
        continue;
      }
      st.n++; st.at = Date.now(); attempts.set(card, st);
      card.setAttribute("data-" + MARKER, "approved");
      try { target.click(); } catch (_) {}
      approvedCount++;
      lastAction = "clicked Allow " + new Date().toLocaleTimeString();
      if (store) store.set({ gaaApprovedCount: approvedCount });
    }
    renderBadge(pending);
  }

  let badge = document.getElementById(MARKER + "-badge");
  let clickBound = false;
  function onBadgeClick() {
    if (superseded()) return;
    enabled = !enabled;
    if (store) store.set({ gaaEnabled: enabled });
    lastAction = enabled ? "enabled" : "disabled";
    scan();
  }
  function renderBadge(pending) {
    if (!document.documentElement) return;
    if (!badge || !badge.isConnected) {
      badge = document.createElement("div");
      badge.id = MARKER + "-badge";
      badge.setAttribute("data-" + MARKER, "badge");
      badge.style.cssText = "position:fixed;right:12px;bottom:90px;z-index:2147483647;font:12px/1.4 -apple-system,system-ui,sans-serif;padding:4px 9px;border-radius:999px;cursor:pointer;user-select:none;box-shadow:0 1px 4px rgba(0,0,0,.25);opacity:.85";
      badge.title = "Gemini Agent Auto-Approve v" + VERSION + ": click to toggle";
      document.documentElement.appendChild(badge);
    }
    // Bind once per instance, even when reusing a badge left by a cleaned-up older instance.
    if (!clickBound) {
      badge.addEventListener("click", onBadgeClick);
      clickBound = true;
    }
    // Only write when values actually differ, so unchanged scans cause no DOM mutations.
    const text = "Gemini auto-approve: " + (enabled ? "ON" : "OFF") + " · " + approvedCount;
    if (badge.textContent !== text) badge.textContent = text;
    const bg = enabled ? "rgb(26, 115, 232)" : "rgb(95, 99, 104)";
    if (badge.style.background !== bg && badge.style.backgroundColor !== bg) badge.style.background = bg;
    if (badge.style.color !== "rgb(255, 255, 255)" && badge.style.color !== "#fff") badge.style.color = "#fff";
    if (badge.dataset.pending !== String(pending)) badge.dataset.pending = String(pending);
    if (badge.dataset.last !== lastAction) badge.dataset.last = lastAction;
    if (badge.dataset.version !== VERSION) badge.dataset.version = VERSION;
  }

  function superseded() {
    if ((Number(window.__geminiAgentAutoApproveGen) || GEN) === GEN) return false;
    try { observer.disconnect(); } catch (_) {}
    if (intervalId) { clearInterval(intervalId); intervalId = null; }
    if (timer) { clearTimeout(timer); timer = null; }
    return true;
  }

  let timer = null;
  function schedule() { if (timer) return; timer = setTimeout(() => { timer = null; scan(); }, 250); }

  function isBadgeNode(n) {
    if (!n) return false;
    const el = n.nodeType === 1 ? n : n.parentElement;
    if (!el) return false;
    const b = badge && badge.isConnected ? badge : document.getElementById(MARKER + "-badge");
    return Boolean(b && (el === b || b.contains(el)));
  }

  // Ignore mutations that only touch our own badge, so badge writes never re-trigger schedule().
  const observer = new MutationObserver((records) => {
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
  let intervalId = null;

  window.__geminiAgentAutoApproveCleanup = () => {
    try { observer.disconnect(); } catch (_) {}
    if (intervalId) clearInterval(intervalId);
    if (timer) clearTimeout(timer);
    const b = document.getElementById(MARKER + "-badge");
    if (b) { try { b.removeEventListener("click", onBadgeClick); } catch (_) {} }
  };

  function start() {
    const existingBadge = document.getElementById(MARKER + "-badge");
    if (existingBadge) {
      const m = (existingBadge.textContent || "").match(/·\s*(\d+)/);
      if (m) approvedCount = Number(m[1]) || 0;
    }
    if (store) {
      store.get({ gaaEnabled: true, gaaApprovedCount: approvedCount }, (r) => {
        enabled = r.gaaEnabled !== false;
        approvedCount = Math.max(approvedCount, Number(r.gaaApprovedCount) || 0);
        scan();
      });
      chrome.storage.onChanged.addListener((ch, area) => {
        if (area === "local" && ch.gaaEnabled) { enabled = ch.gaaEnabled.newValue !== false; scan(); }
      });
    }
    observer.observe(document.documentElement, { childList: true, subtree: true, characterData: true });
    intervalId = setInterval(scan, SCAN_MS);
    scan();
  }
  start();
})();
