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
  const VERSION = "1.5.0";
  window.__geminiAgentAutoApproveVersion = VERSION;
  const MARKER = "gemini-agent-auto-approve";
  const nudge = (typeof NudgeMode !== "undefined" && NudgeMode) ? NudgeMode.attachContentScript({ marker: MARKER }) : null;
  const SCAN_MS = 1500;
  const RETRY_MS = 4000;
  const MAX_ATTEMPTS = 3;
  // v1.3.0: background tasks in the Activity panel (right sidebar) that show a "Needs approval" pill.
  const SIDEBAR_COOLDOWN_MS = 60000;   // back off from a task we opened but could not approve
  const SIDEBAR_SETTLE_MS = 12000;     // how long to wait for an opened task to show its approval card
  const SIDEBAR_GAP_MS = 3000;         // pause between opening sidebar tasks
  const USER_IDLE_MS = 8000;           // grace window after the user typed/clicked before switching tasks
  const MAX_SIDEBAR_OPENS = 3;         // give up (long cooldown) on a task that keeps needing approval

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

  // Returns { pending, actionable, held }:
  //  pending    = visible approval cards (Allow + Don't allow)
  //  actionable = pending cards that are safe and still have click attempts left
  //  held       = pending cards blocked by the denylist
  function scanChat() {
    const cards = findCards();
    let pending = 0, actionable = 0, held = 0;
    for (const [card, { allow, deny }] of cards) {
      const target = allow.find((b) => visible(b) && !disabled(b));
      if (!target || !deny.some(visible)) continue;
      pending++;
      const reason = denyReason(card);
      if (reason) held++;
      const st0 = attempts.get(card) || { n: 0 };
      if (!reason && st0.n < MAX_ATTEMPTS) actionable++;
      if (!enabled) continue;
      const st = attempts.get(card) || { n: 0, at: 0 };
      if (st.n >= MAX_ATTEMPTS || Date.now() - st.at < RETRY_MS) continue;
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
    return { pending, actionable, held };
  }

  function scan() {
    if (superseded()) return;
    const chat = scanChat();
    try { scanSidebar(chat); } catch (_) {}
    renderBadge(chat.pending);
  }

  // ---- Activity panel "Needs approval" tasks (v1.3.0) ----
  // Live DOM (gemini.google.com/agent, Dec 2026): the Activity panel on the right lists background
  // tasks; a task waiting for approval renders a "Needs approval" pill with reply/cancel controls.
  // Completed/running rows are button[data-testid="vega-activity-row-button"].
  let lastUserActivity = Date.now(); // treat page load as activity: wait one idle window before switching tasks
  const sidebarCooldown = new Map();  // task key -> timestamp until which we skip it
  const sidebarOpens = new Map();     // task key -> times we opened it without it clearing
  let sidebarOpen = null;             // { key, at, approvedAtOpen }
  let lastSidebarClick = 0;
  let sidebarWaiting = 0;

  function onUserActivity(e) {
    if (e && e.isTrusted === false) return;
    if (e && isBadgeNode(e.target)) return;
    lastUserActivity = Date.now();
  }

  function composerHasDraft() {
    const boxes = document.querySelectorAll('[contenteditable="true"], textarea');
    for (const b of boxes) {
      if (!visible(b)) continue;
      const t = norm(b.tagName === "TEXTAREA" ? b.value : (b.innerText || b.textContent));
      if (t) return true;
    }
    return false;
  }

  function userBusy() {
    if (Date.now() - lastUserActivity < USER_IDLE_MS) return "recent user input";
    if (composerHasDraft()) return "composer draft";
    return null;
  }

  function inActivityPanel(el) {
    if (el.closest('[data-testid="vega-activity-panel"], [data-testid="vega-activity-spark-header"]')) return true;
    let p = el;
    for (let i = 0; i < 12 && p; i++) {
      if (p.querySelector && p.querySelector('[data-testid="vega-activity-panel"]')) return true;
      p = p.parentElement;
    }
    // Fallback for UI changes: the Activity panel sits on the right side of the viewport.
    const r = el.getBoundingClientRect();
    return r.left > window.innerWidth * 0.6;
  }

  // Task status/control words that are not part of the task title. Gemini renders these adjacent
  // without whitespace in textContent ("Needs approvalreplycancel"), so no \b anchors here.
  const stripTask = (t) => norm(norm(t)
    .replace(/needs approval/ig, " ")
    .replace(/spark_outline|more_horiz|reply|cancel/ig, " ")
    .replace(/\b\d+\s+(sec|secs|min|mins|hr|hrs|hour|hours|day|days)\s+ago\b/ig, " ")
    .replace(/\bjust now\b/ig, " "));

  const pillCount = (el) => [...el.querySelectorAll('button, [role="button"], a, span, div')]
    .filter((n) => /^needs approval$/i.test(norm(n.textContent)) && ![...n.children].some((c) => /^needs approval$/i.test(norm(c.textContent)))).length;

  // Walk up from the pill to the task card: the largest ancestor that holds this pill only and is
  // not the panel itself. That card includes the task title.
  function taskContainer(pill) {
    let c = pill.closest("li") || pill;
    for (let i = 0; i < 8 && c.parentElement; i++) {
      const p = c.parentElement;
      if (p === document.body || p === document.documentElement) break;
      if (p.matches('[data-testid="vega-activity-panel"]') || p.querySelector('[data-testid="vega-activity-panel"]')) break;
      if (pillCount(p) > 1) break;
      if (norm(p.textContent).length > 800) break;
      c = p;
    }
    // Prefer the smallest ancestor that carries a title, if the walk stopped on a controls wrapper.
    if (!stripTask(c.textContent) && c.parentElement && pillCount(c.parentElement) <= 1) c = c.parentElement;
    return c;
  }

  function taskKey(container, pill) {
    const title = stripTask(container.textContent).slice(0, 120);
    if (title) return title;
    const uid = container.getAttribute("data-ve-uid") || pill.getAttribute("data-ve-uid");
    if (uid) return "uid:" + uid;
    const items = [...document.querySelectorAll(".task, li")];
    return "pos:" + items.indexOf(container);
  }

  function clickTargetFor(pill, container) {
    const bad = (b) => /^(reply|cancel|close|more_horiz)$/i.test(label(b)) || /^(reply|cancel|close)$/i.test(norm(b.innerText));
    const own = pill.closest('button, [role="button"], a');
    if (own && !bad(own) && (own === container || container.contains(own))) return own;
    const inner = [...container.querySelectorAll('button, [role="button"], a')].find((b) => !bad(b) && visible(b));
    if (inner) return inner;
    return bad(pill) ? null : pill;
  }

  function findSidebarApprovals() {
    const out = [];
    const seen = new Set();
    const nodes = document.querySelectorAll('button, [role="button"], a, span, div');
    for (const n of nodes) {
      if (!/^needs approval$/i.test(norm(n.textContent))) continue;
      if ([...n.children].some((c) => /^needs approval$/i.test(norm(c.textContent)))) continue;
      if (!visible(n)) continue;
      if (n.closest('[data-testid="vega-turn-list"]')) continue;
      if (!inActivityPanel(n)) continue;
      const container = taskContainer(n);
      if (seen.has(container)) continue;
      const target = clickTargetFor(n, container);
      if (!target || disabled(target)) continue;
      seen.add(container);
      out.push({ pill: n, container, target, key: taskKey(container, n) });
    }
    return out;
  }

  function scanSidebar(chat) {
    sidebarWaiting = 0;
    if (!enabled) { sidebarOpen = null; return; }
    const now = Date.now();
    const items = findSidebarApprovals();
    sidebarWaiting = items.length;
    const present = new Set(items.map((i) => i.key));

    if (sidebarOpen) {
      const o = sidebarOpen;
      if (!present.has(o.key)) {
        sidebarOpens.delete(o.key);
        sidebarOpen = null;
      } else if (chat.held > 0) {
        sidebarCooldown.set(o.key, now + SIDEBAR_COOLDOWN_MS);
        lastAction = "sidebar: held by denylist, backing off " + o.key;
        sidebarOpen = null;
      } else if (chat.actionable > 0) {
        return; // in-chat scan is handling it
      } else if (chat.pending > 0) {
        // Card is visible but no longer clickable (attempts exhausted): back off.
        if (now - o.at > SIDEBAR_SETTLE_MS) {
          sidebarCooldown.set(o.key, now + SIDEBAR_COOLDOWN_MS);
          lastAction = "sidebar: approval did not clear, backing off " + o.key;
          sidebarOpen = null;
        } else return;
      } else if (approvedCount > o.approvedAtOpen) {
        // Approved in the opened task; give the pill time to clear before re-checking.
        if (now - o.at > SIDEBAR_SETTLE_MS) { sidebarCooldown.set(o.key, now + SIDEBAR_COOLDOWN_MS); sidebarOpen = null; }
        else return;
      } else if (now - o.at > SIDEBAR_SETTLE_MS) {
        const n = (sidebarOpens.get(o.key) || 0) + 1;
        sidebarOpens.set(o.key, n);
        sidebarCooldown.set(o.key, now + (n >= MAX_SIDEBAR_OPENS ? SIDEBAR_COOLDOWN_MS * 5 : SIDEBAR_COOLDOWN_MS));
        lastAction = "sidebar: no approvable card, backing off " + o.key;
        sidebarOpen = null;
      } else {
        return; // still loading the opened task
      }
    }

    if (!items.length) return;
    if (chat.actionable > 0) return;         // current chat still has a safe approval the in-chat scan can click
    if (now - lastSidebarClick < SIDEBAR_GAP_MS) return;
    const busy = userBusy();
    if (busy) { lastAction = "sidebar: waiting (" + busy + ")"; return; }
    const next = items.find((i) => !((sidebarCooldown.get(i.key) || 0) > now));
    if (!next) { lastAction = "sidebar: all Needs approval tasks cooling down"; return; }
    lastSidebarClick = now;
    sidebarOpen = { key: next.key, at: now, approvedAtOpen: approvedCount };
    next.container.setAttribute("data-" + MARKER + "-sidebar", "opened");
    lastAction = "sidebar: opened " + next.key + " " + new Date().toLocaleTimeString();
    try { next.target.click(); } catch (_) {}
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
    if (badge.dataset.sidebarWaiting !== String(sidebarWaiting)) badge.dataset.sidebarWaiting = String(sidebarWaiting);
  }

  function superseded() {
    if ((Number(window.__geminiAgentAutoApproveGen) || GEN) === GEN) return false;
    try { observer.disconnect(); } catch (_) {}
    if (intervalId) { clearInterval(intervalId); intervalId = null; }
    if (timer) { clearTimeout(timer); timer = null; }
    removeUserActivityListeners();
    return true;
  }

  let timer = null;
  function schedule() { if (timer) return; timer = setTimeout(() => { timer = null; scan(); }, 250); }

  function isBadgeNode(n) {
    if (!n) return false;
    const el = n.nodeType === 1 ? n : n.parentElement;
    if (!el) return false;
    const b = badge && badge.isConnected ? badge : document.getElementById(MARKER + "-badge");
    if (b && (el === b || b.contains(el))) return true;
    const t = document.getElementById(MARKER + "-nudge");
    return Boolean(t && (el === t || t.contains(el)));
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

  const USER_EVENTS = ["keydown", "pointerdown", "input", "wheel", "touchstart"];
  function removeUserActivityListeners() {
    for (const t of USER_EVENTS) { try { document.removeEventListener(t, onUserActivity, true); } catch (_) {} }
  }

  window.__geminiAgentAutoApproveCleanup = () => {
    removeUserActivityListeners();
    if (nudge) { try { nudge.stop(); } catch (_) {} }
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
        // The popup's Reset button zeroes gaaApprovedCount; mirror it in the badge.
        if (area === "local" && ch.gaaApprovedCount) { approvedCount = Math.max(0, Number(ch.gaaApprovedCount.newValue) || 0); scan(); }
      });
    }
    for (const t of USER_EVENTS) document.addEventListener(t, onUserActivity, { capture: true, passive: true });
    observer.observe(document.documentElement, { childList: true, subtree: true, characterData: true });
    intervalId = setInterval(scan, SCAN_MS);
    scan();
  }
  start();
})();
