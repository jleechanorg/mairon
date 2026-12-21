(() => {
  "use strict";
  const RT = (typeof ApprovalRuntime !== "undefined" && ApprovalRuntime) || null;
  const VERSION = "1.5.0";
  const MARKER = "gemini-agent-auto-approve";
  const generation = RT ? RT.createGeneration({ genKey: "__geminiAgentAutoApproveGen", cleanupKey: "__geminiAgentAutoApproveCleanup", versionKey: "__geminiAgentAutoApproveVersion", version: VERSION })
    : { gen: (Number(window.__geminiAgentAutoApproveGen) || 0) + 1, superseded: () => false, setCleanup: (fn) => { window.__geminiAgentAutoApproveCleanup = fn; } };
  if (!RT) {
    const GEN0 = (Number(window.__geminiAgentAutoApproveGen) || 0) + 1;
    window.__geminiAgentAutoApproveGen = GEN0;
    if (typeof window.__geminiAgentAutoApproveCleanup === "function") { try { window.__geminiAgentAutoApproveCleanup(); } catch (_) {} }
    window.__geminiAgentAutoApproveVersion = VERSION;
  }
  window.__geminiAgentAutoApproveLoaded = true;
  const ALLOWED_PATH_RE = /^\/(?:u\/\d+\/)?agent(?:\/|$)/i;
  function isAllowedUrl(href) {
    try {
      const u = new URL(href || (typeof location !== "undefined" ? location.href : ""));
      return u.origin === "https://gemini.google.com" && ALLOWED_PATH_RE.test(u.pathname);
    } catch (_) {
      return false;
    }
  }
  const nudge = (typeof NudgeMode !== "undefined" && NudgeMode) ? NudgeMode.attachContentScript({ marker: MARKER, isAllowedUrl }) : null;
  const SCAN_MS = 1500;
  const RETRY_MS = 4000;
  const MAX_ATTEMPTS = 3;
  // v1.3.0: background tasks in the Activity panel (right sidebar) that show a "Needs approval" pill.
  const SIDEBAR_COOLDOWN_MS = 60000;   // back off from a task we opened but could not approve
  const SIDEBAR_SETTLE_MS = 12000;     // how long to wait for an opened task to show its approval card
  const SIDEBAR_GAP_MS = 3000;         // pause between opening sidebar tasks
  const USER_IDLE_MS = 8000;           // grace window after the user typed/clicked before switching tasks
  const MAX_SIDEBAR_OPENS = 3;         // give up (long cooldown) on a task that keeps needing approval

  function commandText(card) {
    const t = card.innerText || "";
    const a = t.search(/\n\s*Command\s*\n/);
    const b = t.search(/Review actions and info/i);
    if (a >= 0 && b > a) return t.slice(a, b);
    return t;
  }

  // Payment holds: cards whose text matches a real payment/billing action are held.
  function paymentReason(card) {
    const t = commandText(card);
    if (typeof PaymentHold !== 'undefined' && PaymentHold && PaymentHold.isPaymentText(t)) return 'payment: ' + PaymentHold.paymentMatch(t);
    return null;
  }

  let enabled = true;
  let approvedCount = 0;
  let lastAction = "idle";
  const attempts = new WeakMap();
  const store = (typeof chrome !== "undefined" && chrome.storage && chrome.storage.local) ? chrome.storage.local : null;

  const norm = (s) => (s || "").replace(/\s+/g, " ").trim();
  const label = (b) => norm(b.innerText || b.textContent || b.getAttribute("aria-label"));

  const visible = RT ? RT.visible : (el) => {
    if (!el || !el.isConnected) return false;
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return false;
    const s = getComputedStyle(el);
    return s.display !== "none" && s.visibility !== "hidden" && s.opacity !== "0";
  };
  const disabled = (b) => Boolean(b.disabled || b.getAttribute("aria-disabled") === "true");

  const APPROVAL_CARD_RE = /turn on network access|enable network access|network access for remote computer|needs your approval|allow access|permission|confirm action/i;

  function hasButtonLabel(el, match) {
    return [...el.querySelectorAll('button, [role="button"]')].some((b) => match(label(b).toLowerCase()));
  }

  function cardFor(btn) {
    let c = btn;
    for (let i = 0; i < 12 && c.parentElement; i++) {
      c = c.parentElement;
      const t = c.innerText || "";
      if (/flagged as potentially unsafe/i.test(t) && /Run Command/i.test(t)) return c;
      if (
        t.length <= 2000 &&
        APPROVAL_CARD_RE.test(t) &&
        hasButtonLabel(c, (l) => l === "allow") &&
        hasButtonLabel(c, (l) => l === "don't allow" || l === "don’t allow" || l === "deny")
      ) {
        return c;
      }
    }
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
  //  held       = pending cards blocked by a payment hold
  function scanChat() {
    const cards = findCards();
    let pending = 0, actionable = 0, held = 0;
    for (const [card, { allow, deny }] of cards) {
      const target = allow.find((b) => visible(b) && !disabled(b));
      if (!target || !deny.some(visible)) continue;
      pending++;
      const reason = paymentReason(card);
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
    if (!isAllowedUrl()) {
      if (badgeApi) badgeApi.destroy();
      const b = document.getElementById(MARKER + "-badge");
      if (b && b.remove) b.remove();
      return;
    }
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
        lastAction = "sidebar: held (payment), backing off " + o.key;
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

  const badgeApi = RT ? RT.createBadge({
    id: MARKER + "-badge", marker: MARKER, title: "Gemini Agent Auto-Approve v" + VERSION + ": click to toggle",
    prefix: "Gemini auto-approve: ", version: VERSION, color: "rgb(26, 115, 232)",
    onToggle: () => {
      if (superseded()) return;
      enabled = !enabled;
      if (store) store.set({ gaaEnabled: enabled });
      lastAction = enabled ? "enabled" : "disabled";
      scan();
    },
  }) : null;
  let badgeFallback = document.getElementById(MARKER + "-badge");
  let clickBound = false;
  function onBadgeClick() {
    if (superseded()) return;
    enabled = !enabled;
    if (store) store.set({ gaaEnabled: enabled });
    lastAction = enabled ? "enabled" : "disabled";
    scan();
  }
  function renderBadge(pending) {
    if (badgeApi) {
      badgeApi.render({ enabled, count: approvedCount, pending, lastAction, version: VERSION, sidebarWaiting });
      return;
    }
    if (!document.documentElement) return;
    if (!badgeFallback || !badgeFallback.isConnected) {
      badgeFallback = document.createElement("div");
      badgeFallback.id = MARKER + "-badge";
      badgeFallback.setAttribute("data-" + MARKER, "badge");
      badgeFallback.style.cssText = "position:fixed;right:12px;bottom:90px;z-index:2147483647;font:12px/1.4 -apple-system,system-ui,sans-serif;padding:4px 9px;border-radius:999px;cursor:pointer;user-select:none;box-shadow:0 1px 4px rgba(0,0,0,.25);opacity:.85";
      badgeFallback.title = "Gemini Agent Auto-Approve v" + VERSION + ": click to toggle";
      document.documentElement.appendChild(badgeFallback);
    }
    if (!clickBound) { badgeFallback.addEventListener("click", onBadgeClick); clickBound = true; }
    const text = "Gemini auto-approve: " + (enabled ? "ON" : "OFF") + " · " + approvedCount;
    if (badgeFallback.textContent !== text) badgeFallback.textContent = text;
    const bg = enabled ? "rgb(26, 115, 232)" : "rgb(95, 99, 104)";
    if (badgeFallback.style.background !== bg && badgeFallback.style.backgroundColor !== bg) badgeFallback.style.background = bg;
    if (badgeFallback.style.color !== "rgb(255, 255, 255)" && badgeFallback.style.color !== "#fff") badgeFallback.style.color = "#fff";
    if (badgeFallback.dataset.pending !== String(pending)) badgeFallback.dataset.pending = String(pending);
    if (badgeFallback.dataset.last !== lastAction) badgeFallback.dataset.last = lastAction;
    if (badgeFallback.dataset.version !== VERSION) badgeFallback.dataset.version = VERSION;
    if (badgeFallback.dataset.sidebarWaiting !== String(sidebarWaiting)) badgeFallback.dataset.sidebarWaiting = String(sidebarWaiting);
  }

  function superseded() {
    if (RT) {
      if (!generation.superseded()) return false;
    } else if ((Number(window.__geminiAgentAutoApproveGen) || (Number(window.__geminiAgentAutoApproveGen) || 0)) === (Number(window.__geminiAgentAutoApproveGen) || 0)) return false;
    removeUserActivityListeners();
    return true;
  }

  let timer = null;
  let intervalId = null;
  const userEvents = ["keydown", "pointerdown", "input", "wheel", "touchstart"];
  function removeUserActivityListeners() {
    for (const t of userEvents) { try { document.removeEventListener(t, onUserActivity, true); } catch (_) {} }
  }
  const scheduler = RT ? RT.createScheduler({
    scheduleMs: 250, intervalMs: SCAN_MS, onScan: () => scan(), shadowRoots: false,
    badgeId: MARKER + "-badge", nudgeId: MARKER + "-nudge",
    isBadgeElement: () => false,
    isIgnoredNode: (n) => {
      if (!n) return false;
      const el = n.nodeType === 1 ? n : n.parentElement;
      if (!el) return false;
      const b = document.getElementById(MARKER + "-badge");
      if (b && (el === b || b.contains(el))) return true;
      const t = document.getElementById(MARKER + "-nudge");
      return Boolean(t && (el === t || t.contains(el)));
    },
  }) : null;
  function schedule() { if (scheduler) { scheduler.schedule(); return; } if (timer) return; timer = setTimeout(() => { timer = null; scan(); }, 250); }
  function isBadgeNodeFallback(n) {
    if (!n) return false;
    const el = n.nodeType === 1 ? n : n.parentElement;
    if (!el) return false;
    const b = badgeFallback && badgeFallback.isConnected ? badgeFallback : document.getElementById(MARKER + "-badge");
    if (b && (el === b || b.contains(el))) return true;
    const t = document.getElementById(MARKER + "-nudge");
    return Boolean(t && (el === t || t.contains(el)));
  }
  const observerFallback = new MutationObserver((records) => {
    for (const rec of records) {
      if (isBadgeNodeFallback(rec.target)) continue;
      if (rec.type === "childList") {
        const changed = [...rec.addedNodes, ...rec.removedNodes];
        if (changed.length && changed.every((n) => n.nodeType === 1 && (n.id === MARKER + "-badge" || n.id === MARKER + "-nudge"))) continue;
      }
      schedule();
      return;
    }
  });

  function cleanup() {
    if (scheduler) scheduler.stop();
    else {
      try { observerFallback.disconnect(); } catch (_) {}
      if (intervalId) clearInterval(intervalId);
      if (timer) clearTimeout(timer);
    }
    if (badgeApi) badgeApi.destroy();
    else { const b = document.getElementById(MARKER + "-badge"); if (b) { try { b.removeEventListener("click", onBadgeClick); } catch (_) {} } clickBound = false; }
    removeUserActivityListeners();
    if (nudge) { try { nudge.stop(); } catch (_) {} }
  }
  if (RT) generation.setCleanup(cleanup);
  else window.__geminiAgentAutoApproveCleanup = cleanup;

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
    for (const t of userEvents) document.addEventListener(t, onUserActivity, { capture: true, passive: true });
    if (scheduler) scheduler.start();
    else { observerFallback.observe(document.documentElement, { childList: true, subtree: true, characterData: true }); intervalId = setInterval(scan, SCAN_MS); }
    scan();
  }
  start();
})();
